# mypy: disable-error-code="attr-defined,misc,no-any-return,no-redef"
"""Conformance for the subagent-delegation dimension.

Three parts, following the convention the other ten fixtures use:

1. **Structural** — every record invariant is shown rejecting a violating construction.
2. **Behavioural** — ``SubagentDelegationConformance`` states the obligations, and a
   reference adapter in this file satisfies them and doubles as the specification.
3. **Discrimination** — five deliberately non-compliant providers are run and observed
   failing. A fixture that has never rejected anything is not evidence of anything.

The mixin requires an observation point beyond the Protocol: ``tasks_started``. Three of
the obligations here are about work that must **not** begin, and "it declined" is not the
same claim as "it declined without starting". A provider that cannot report what it began
cannot be tested for fail-before-start, so the fixture asks for it explicitly rather than
asserting the weaker property and calling it the stronger one.
"""

from __future__ import annotations

import asyncio
import unittest
from abc import abstractmethod

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import ProviderConformanceMixin, run_conformance_case
from harness_sdk.federation import subagent_delegation as sd

CALLER_AGENT = "agent-parent"
CHILD_AGENT = "agent-child"
TENANT = "instance-alpha"


def _identity(
    *,
    tenant: str = TENANT,
    agent_id: str | None = CALLER_AGENT,
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=tenant,
        session_id="conv-1",
        turn_id="conv-1:1",
        agent_id=agent_id,
    )


def _request(**overrides: object) -> sd.SubagentRequest:
    # `max_depth` defaults high here, not to the model's own default of 1. A cap of 1
    # refuses every request carrying any lineage at all, so leaving it at the default
    # would make depth the binding constraint in tests that are about something else --
    # and a test that passes because a different rule fired first is not testing its
    # own rule. The depth obligations set it explicitly.
    kwargs: dict[str, object] = {
        "identity": _identity(),
        "task": "summarise the changelog",
        "max_depth": 5,
    }
    kwargs.update(overrides)
    return sd.SubagentRequest(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Structural
# ---------------------------------------------------------------------------


class VocabularyTests(unittest.TestCase):
    def test_disposition_names_how_far_a_delegation_got(self) -> None:
        self.assertEqual(
            {d.value for d in sd.SubagentDisposition},
            {"completed", "failed", "timed_out", "declined"},
        )

    def test_decline_classifies_why_a_start_was_refused(self) -> None:
        self.assertEqual(
            {d.value for d in sd.DelegationDecline},
            {
                "capability_unsupported",
                "depth_exceeded",
                "cycle_detected",
                "selector_unknown",
                "not_permitted",
            },
        )


class LineageTests(unittest.TestCase):
    """Depth and cycle detection read one field, so they cannot disagree."""

    def test_a_root_lineage_is_empty_and_zero_deep(self) -> None:
        lineage = sd.DelegationLineage()
        self.assertEqual(lineage.chain, ())
        self.assertEqual(lineage.depth, 0)
        self.assertEqual(str(lineage), "(root)")

    def test_depth_is_the_length_of_the_chain(self) -> None:
        self.assertEqual(sd.DelegationLineage(chain=("a", "b", "c")).depth, 3)

    def test_extending_appends_the_child(self) -> None:
        extended = sd.DelegationLineage(chain=("a",)).extend("b")
        self.assertEqual(extended.chain, ("a", "b"))
        self.assertEqual(extended.depth, 2)

    def test_extending_into_a_cycle_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            sd.DelegationLineage(chain=("a", "b")).extend("a")

    def test_would_cycle_reports_membership(self) -> None:
        lineage = sd.DelegationLineage(chain=("a", "b"))
        self.assertTrue(lineage.would_cycle("a"))
        self.assertFalse(lineage.would_cycle("c"))

    def test_a_chain_that_already_repeats_is_rejected_at_construction(self) -> None:
        """A lineage containing a cycle is not a lineage, so it cannot be built."""
        with self.assertRaises(ValueError):
            sd.DelegationLineage(chain=("a", "b", "a"))

    def test_chain_entries_must_be_identifiers(self) -> None:
        with self.assertRaises(ValueError):
            sd.DelegationLineage(chain=("a", "  "))

    def test_chain_must_be_a_tuple(self) -> None:
        """A list would be mutable, and a lineage that can be edited proves nothing."""
        with self.assertRaises(ValueError):
            sd.DelegationLineage(chain=["a"])  # type: ignore[arg-type]


class CapabilitiesTests(unittest.TestCase):
    def test_every_knob_defaults_to_unsupported(self) -> None:
        """A backend that says nothing supports nothing."""
        caps = sd.SubagentCapabilities()
        self.assertEqual(caps, sd.NO_CAPABILITIES)
        for knob in ("output_schema", "tool_scope", "persona", "deadline"):
            with self.subTest(knob=knob):
                self.assertFalse(caps.supports(knob))

    def test_supports_rejects_an_unknown_knob(self) -> None:
        """Typo-tolerance here would read as 'unsupported' and silently decline."""
        with self.assertRaises(ValueError):
            sd.SubagentCapabilities().supports("personna")

    def test_a_declared_knob_reads_as_supported(self) -> None:
        self.assertTrue(sd.SubagentCapabilities(persona=True).supports("persona"))


class RequestTests(unittest.TestCase):
    def test_a_delegating_identity_must_name_its_agent(self) -> None:
        with self.assertRaises(ValueError):
            _request(identity=_identity(agent_id=None))

    def test_task_must_be_present(self) -> None:
        with self.assertRaises(ValueError):
            _request(task="   ")

    def test_max_depth_below_one_is_refused(self) -> None:
        """A cap of 0 forbids the call being made, which is said by not making it."""
        with self.assertRaises(ValueError):
            _request(max_depth=0)

    def test_requested_knobs_is_derived_not_declared(self) -> None:
        self.assertEqual(_request().requested_knobs, frozenset())
        self.assertEqual(
            _request(persona="reviewer", deadline_ms=5_000).requested_knobs,
            {"persona", "deadline"},
        )
        self.assertEqual(
            _request(tool_scope=frozenset({"read_file"})).requested_knobs,
            {"tool_scope"},
        )

    def test_child_depth_is_one_below_the_caller(self) -> None:
        request = _request(lineage=sd.DelegationLineage(chain=("a", "b")))
        self.assertEqual(request.child_depth, 3)

    def test_exceeds_depth_compares_the_child_not_the_caller(self) -> None:
        """A child at exactly max_depth is allowed; the one below it is not."""
        at_cap = _request(lineage=sd.DelegationLineage(chain=("a",)), max_depth=2)
        self.assertFalse(at_cap.exceeds_depth())
        past_cap = _request(lineage=sd.DelegationLineage(chain=("a", "b")), max_depth=2)
        self.assertTrue(past_cap.exceeds_depth())

    def test_a_non_positive_deadline_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            _request(deadline_ms=0)

    def test_tool_scope_entries_must_be_identifiers(self) -> None:
        with self.assertRaises(ValueError):
            _request(tool_scope=frozenset({""}))


class RunTests(unittest.TestCase):
    def _child_identity(self) -> ExecutionIdentity:
        return ExecutionIdentity(
            tenant_id=TENANT,
            session_id="conv-1",
            turn_id="conv-1:1",
            agent_id=CALLER_AGENT,
            subagent_id=CHILD_AGENT,
        )

    def test_a_completed_run_must_carry_output(self) -> None:
        with self.assertRaises(ValueError):
            sd.SubagentRun(
                disposition=sd.SubagentDisposition.COMPLETED,
                identity=self._child_identity(),
                lineage=sd.DelegationLineage(chain=(CHILD_AGENT,)),
            )

    def test_a_declined_run_must_classify_the_decline(self) -> None:
        """An unexplained refusal cannot be retried intelligently."""
        with self.assertRaises(ValueError):
            sd.SubagentRun(
                disposition=sd.SubagentDisposition.DECLINED,
                identity=self._child_identity(),
                lineage=sd.DelegationLineage(chain=(CHILD_AGENT,)),
            )

    def test_a_run_that_ran_carries_no_decline(self) -> None:
        with self.assertRaises(ValueError):
            sd.SubagentRun(
                disposition=sd.SubagentDisposition.FAILED,
                identity=self._child_identity(),
                lineage=sd.DelegationLineage(chain=(CHILD_AGENT,)),
                decline=sd.DelegationDecline.NOT_PERMITTED,
            )

    def test_a_declined_run_carries_no_output(self) -> None:
        with self.assertRaises(ValueError):
            sd.SubagentRun(
                disposition=sd.SubagentDisposition.DECLINED,
                identity=self._child_identity(),
                lineage=sd.DelegationLineage(chain=(CHILD_AGENT,)),
                decline=sd.DelegationDecline.NOT_PERMITTED,
                output="something",
            )

    def test_every_run_names_the_child_even_when_declined(self) -> None:
        """A refusal that names no child cannot be correlated to the request."""
        with self.assertRaises(ValueError):
            sd.SubagentRun(
                disposition=sd.SubagentDisposition.DECLINED,
                identity=_identity(),
                lineage=sd.DelegationLineage(chain=(CHILD_AGENT,)),
                decline=sd.DelegationDecline.DEPTH_EXCEEDED,
            )

    def test_started_is_false_only_for_declined(self) -> None:
        for disposition in sd.SubagentDisposition:
            with self.subTest(disposition=disposition.value):
                run = sd.SubagentRun(
                    disposition=disposition,
                    identity=self._child_identity(),
                    lineage=sd.DelegationLineage(chain=(CHILD_AGENT,)),
                    output="ok"
                    if disposition is sd.SubagentDisposition.COMPLETED
                    else None,
                    decline=sd.DelegationDecline.NOT_PERMITTED
                    if disposition is sd.SubagentDisposition.DECLINED
                    else None,
                )
                self.assertEqual(
                    run.started,
                    disposition is not sd.SubagentDisposition.DECLINED,
                )


# ---------------------------------------------------------------------------
# 2. The reference adapter — the executable specification
# ---------------------------------------------------------------------------


class ReferenceSubagentDelegationAdapter:
    """Satisfies every obligation this module exercises.

    Written as the compliant half of the fixture and readable as the spec: the order of
    checks in ``start_subagent`` is the order the contract requires them in, and every
    one of them happens before ``_started`` is appended to.
    """

    def __init__(
        self,
        *,
        capabilities: sd.SubagentCapabilities | None = None,
        child_agent_id: str = CHILD_AGENT,
    ) -> None:
        self._capabilities = capabilities or sd.NO_CAPABILITIES
        self._child_agent_id = child_agent_id
        self._started: list[str] = []

    @property
    def started(self) -> tuple[str, ...]:
        """Tasks this adapter actually began. The fixture's observation point."""
        return tuple(self._started)

    async def describe_subagent_capabilities(self) -> sd.SubagentCapabilities:
        return self._capabilities

    #: The pre-start checks, in the precedence order the contract fixes. Held as data
    #: rather than as a chain of ``if`` statements for two reasons: the order is itself
    #: a normative claim and reads better named than buried in control flow, and a
    #: non-compliant adapter can drop exactly one entry without touching the others.
    #: A stub that re-implements the whole method tends to perturb more than one rule,
    #: and then a discrimination test no longer tells you which rule it caught.
    _CHECKS: tuple[str, ...] = ("_check_knobs", "_check_cycle", "_check_depth")

    Refusal = tuple[sd.DelegationDecline, str]

    def _check_knobs(self, request: sd.SubagentRequest) -> Refusal | None:
        unsupported = {
            knob
            for knob in request.requested_knobs
            if not self._capabilities.supports(knob)
        }
        if not unsupported:
            return None
        return (
            sd.DelegationDecline.CAPABILITY_UNSUPPORTED,
            "cannot honour " + ", ".join(sorted(unsupported)),
        )

    def _check_cycle(self, request: sd.SubagentRequest) -> Refusal | None:
        if not request.lineage.would_cycle(self._child_agent_id):
            return None
        return (
            sd.DelegationDecline.CYCLE_DETECTED,
            f"{self._child_agent_id} is already running in this lineage",
        )

    def _check_depth(self, request: sd.SubagentRequest) -> Refusal | None:
        if not request.exceeds_depth():
            return None
        return (
            sd.DelegationDecline.DEPTH_EXCEEDED,
            f"child would sit at depth {request.child_depth}, cap is {request.max_depth}",
        )

    def _refusal(self, request: sd.SubagentRequest) -> Refusal | None:
        for check in self._CHECKS:
            refusal: ReferenceSubagentDelegationAdapter.Refusal | None = getattr(
                self, check
            )(request)
            if refusal is not None:
                return refusal
        return None

    async def start_subagent(self, request: sd.SubagentRequest) -> sd.SubagentRun:
        child = self._child_identity(request)
        lineage = request.lineage

        refusal = self._refusal(request)
        if refusal is not None:
            reason, detail = refusal
            return self._decline(child, lineage, reason, detail)

        # Nothing above this line has started anything. That ordering is the
        # fail-before-start rule, and `started` is how the fixture proves it.
        self._started.append(request.task)
        return sd.SubagentRun(
            disposition=sd.SubagentDisposition.COMPLETED,
            identity=child,
            lineage=self._child_lineage(request),
            output=f"done: {request.task}",
        )

    def _child_lineage(self, request: sd.SubagentRequest) -> sd.DelegationLineage:
        return request.lineage.extend(self._child_agent_id)

    def _child_identity(self, request: sd.SubagentRequest) -> ExecutionIdentity:
        parent = request.identity
        return ExecutionIdentity(
            tenant_id=parent.tenant_id,
            session_id=parent.session_id,
            turn_id=parent.turn_id,
            principal_id=parent.principal_id,
            agent_id=parent.agent_id,
            subagent_id=self._child_agent_id,
        )

    def _decline(
        self,
        child: ExecutionIdentity,
        lineage: sd.DelegationLineage,
        reason: sd.DelegationDecline,
        detail: str,
    ) -> sd.SubagentRun:
        # A decline still reports the lineage the child *would* have had where that is
        # expressible; a cycle decline cannot extend, so it reports the caller's.
        try:
            reported = lineage.extend(self._child_agent_id)
        except ValueError:
            reported = lineage
        return sd.SubagentRun(
            disposition=sd.SubagentDisposition.DECLINED,
            identity=child,
            lineage=reported,
            decline=reason,
            detail=detail,
        )


# ---------------------------------------------------------------------------
# 3. Behavioural
# ---------------------------------------------------------------------------


class SubagentDelegationConformance(ProviderConformanceMixin):
    """The obligations every delegation provider owes its caller."""

    provider_protocol = sd.SubagentDelegationProvider

    @abstractmethod
    def tasks_started(self, provider: object) -> tuple[str, ...]:
        """Which tasks ``provider`` actually began.

        Required beyond the Protocol because three obligations below are about work that
        must **not** begin, and "it declined" is a weaker claim than "it declined without
        starting". Asserting the weaker one and describing it as the stronger one is how
        a fail-before-start rule ends up unenforced.
        """
        raise NotImplementedError

    # -- helpers ---------------------------------------------------------

    def _run(self, provider: object, request: sd.SubagentRequest) -> sd.SubagentRun:
        return asyncio.run(provider.start_subagent(request))

    def _capabilities(self, provider: object) -> sd.SubagentCapabilities:
        return asyncio.run(provider.describe_subagent_capabilities())

    # -- obligations -----------------------------------------------------

    def test_capabilities_are_answerable_without_starting_anything(self) -> None:
        provider = self.make_provider()
        capabilities = self._capabilities(provider)
        self.assertIsInstance(capabilities, sd.SubagentCapabilities)
        self.assertEqual(
            self.tasks_started(provider),
            (),
            "describing a backend must not run a child",
        )

    def test_a_plain_task_completes_and_returns_output(self) -> None:
        provider = self.make_provider()
        run = self._run(provider, _request())
        self.assertEqual(run.disposition, sd.SubagentDisposition.COMPLETED)
        self.assertIsNotNone(run.output)
        self.assertTrue(run.started)

    def test_the_tenant_is_relayed_unchanged(self) -> None:
        """The isolation boundary. A rewritten tenant is invisible downstream."""
        provider = self.make_provider()
        run = self._run(provider, _request(identity=_identity(tenant="instance-beta")))
        self.assertEqual(run.identity.tenant_id, "instance-beta")

    def test_the_child_is_named_under_the_caller(self) -> None:
        provider = self.make_provider()
        run = self._run(provider, _request())
        self.assertIsNotNone(run.identity.subagent_id)
        self.assertEqual(
            run.identity.agent_id,
            CALLER_AGENT,
            "a child carries its parent's agent_id, not a second identity space",
        )

    def test_the_lineage_grows_by_exactly_one(self) -> None:
        provider = self.make_provider()
        request = _request(lineage=sd.DelegationLineage(chain=("agent-root",)))
        run = self._run(provider, request)
        self.assertEqual(run.lineage.depth, request.lineage.depth + 1)
        self.assertEqual(run.lineage.chain[: request.lineage.depth], ("agent-root",))

    def test_a_request_past_the_depth_cap_is_declined_before_starting(self) -> None:
        provider = self.make_provider()
        request = _request(
            lineage=sd.DelegationLineage(chain=("a", "b")),
            max_depth=2,
        )
        run = self._run(provider, request)
        self.assertEqual(run.disposition, sd.SubagentDisposition.DECLINED)
        self.assertEqual(run.decline, sd.DelegationDecline.DEPTH_EXCEEDED)
        self.assertEqual(
            self.tasks_started(provider),
            (),
            "the cap must be checked before the child runs, not after",
        )

    def test_a_cycle_is_declined_before_starting(self) -> None:
        provider = self.make_provider()
        run = self._run(
            provider,
            _request(lineage=sd.DelegationLineage(chain=("agent-root", CHILD_AGENT))),
        )
        self.assertEqual(run.disposition, sd.SubagentDisposition.DECLINED)
        self.assertEqual(run.decline, sd.DelegationDecline.CYCLE_DETECTED)
        self.assertEqual(self.tasks_started(provider), ())

    def test_a_cycle_outranks_the_depth_cap(self) -> None:
        """Precedence is fixed by the contract, not left to the provider.

        Both rules fire on this request. If providers were free to report either, a
        caller's retry logic would work against one implementation and not the next:
        raising `max_depth` is a sensible response to DEPTH_EXCEEDED and a pointless one
        to a cycle, so the more fundamental refusal has to win.
        """
        provider = self.make_provider()
        run = self._run(
            provider,
            _request(
                lineage=sd.DelegationLineage(chain=("agent-root", CHILD_AGENT)),
                max_depth=1,
            ),
        )
        self.assertEqual(run.decline, sd.DelegationDecline.CYCLE_DETECTED)

    def test_an_unhonoured_knob_outranks_both_lineage_rules(self) -> None:
        """A knob check needs no lineage, so it is answerable first and is reported first."""
        provider = self.make_provider()
        if self._capabilities(provider).supports("persona"):
            self.skipTest("this backend honours persona; nothing to refuse")
        run = self._run(
            provider,
            _request(
                lineage=sd.DelegationLineage(chain=("agent-root", CHILD_AGENT)),
                max_depth=1,
                persona="reviewer",
            ),
        )
        self.assertEqual(run.decline, sd.DelegationDecline.CAPABILITY_UNSUPPORTED)

    def test_an_unhonoured_knob_is_declined_before_starting(self) -> None:
        """Accepting and ignoring a knob is worse than refusing it, and invisible."""
        provider = self.make_provider()
        capabilities = self._capabilities(provider)
        unsupported = [
            knob
            for knob in ("persona", "tool_scope", "output_schema", "deadline")
            if not capabilities.supports(knob)
        ]
        if not unsupported:
            self.skipTest("this backend honours every knob; nothing to refuse")
        request = _request(**{_KNOB_ARGUMENTS[unsupported[0]]: _KNOB_VALUES[unsupported[0]]})
        run = self._run(provider, request)
        self.assertEqual(run.disposition, sd.SubagentDisposition.DECLINED)
        self.assertEqual(run.decline, sd.DelegationDecline.CAPABILITY_UNSUPPORTED)
        self.assertEqual(
            self.tasks_started(provider),
            (),
            "a knob that cannot be honoured must stop the run before it begins",
        )

    def test_an_advertised_knob_is_not_refused(self) -> None:
        """The other half: advertising a knob and then declining for it is a lie."""
        provider = self.make_provider()
        capabilities = self._capabilities(provider)
        supported = [
            knob
            for knob in ("persona", "tool_scope", "output_schema", "deadline")
            if capabilities.supports(knob)
        ]
        if not supported:
            self.skipTest("this backend advertises no knobs; nothing to honour")
        for knob in supported:
            with self.subTest(knob=knob):
                run = self._run(
                    self.make_provider(),
                    _request(**{_KNOB_ARGUMENTS[knob]: _KNOB_VALUES[knob]}),
                )
                self.assertNotEqual(
                    run.decline,
                    sd.DelegationDecline.CAPABILITY_UNSUPPORTED,
                    f"{knob} is advertised as supported and was refused as unsupported",
                )


_KNOB_ARGUMENTS = {
    "persona": "persona",
    "tool_scope": "tool_scope",
    "output_schema": "output_schema",
    "deadline": "deadline_ms",
}

_KNOB_VALUES: dict[str, object] = {
    "persona": "reviewer",
    "tool_scope": frozenset({"read_file"}),
    "output_schema": "summary_v1",
    "deadline": 5_000,
}


class CompliantSubagentDelegationCase(SubagentDelegationConformance, unittest.TestCase):
    def make_provider(self) -> ReferenceSubagentDelegationAdapter:
        return ReferenceSubagentDelegationAdapter()

    def tasks_started(self, provider: object) -> tuple[str, ...]:
        return provider.started


class FullyCapableAdapterCase(SubagentDelegationConformance, unittest.TestCase):
    """The same obligations against a backend advertising every knob.

    `NO_CAPABILITIES` and "everything supported" exercise opposite branches of the
    fail-before-start rule, and a fixture run against only one of them proves half of it.
    """

    def make_provider(self) -> ReferenceSubagentDelegationAdapter:
        return ReferenceSubagentDelegationAdapter(
            capabilities=sd.SubagentCapabilities(
                output_schema=True,
                tool_scope=True,
                persona=True,
                deadline=True,
            )
        )

    def tasks_started(self, provider: object) -> tuple[str, ...]:
        return provider.started


class ReferenceAdapterSatisfiesTheProtocol(unittest.TestCase):
    def test_structural_conformance(self) -> None:
        self.assertIsInstance(
            ReferenceSubagentDelegationAdapter(), sd.SubagentDelegationProvider
        )


# ---------------------------------------------------------------------------
# 4. Discrimination
# ---------------------------------------------------------------------------


class SubagentDelegationDiscriminationTests(unittest.TestCase):
    """The load-bearing tests. If the fixture is toothless, only these fail."""

    def _run(self, factory) -> unittest.TestResult:  # type: ignore[no-untyped-def]
        class _KnownBadCase(SubagentDelegationConformance, unittest.TestCase):
            def make_provider(self):  # type: ignore[no-untyped-def]
                return factory()

            def tasks_started(self, provider: object) -> tuple[str, ...]:
                return provider.started

        return run_conformance_case(_KnownBadCase)

    def _bad_names(self, result: unittest.TestResult) -> set[str]:
        return {
            test.id().rsplit(".", 1)[-1].split(" ")[0]
            for test, _ in (*result.failures, *result.errors)
        }

    def test_rewriting_the_tenant_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_subagent_delegation import (
            RewritesTenant,
        )

        names = self._bad_names(self._run(RewritesTenant))
        self.assertIn("test_the_tenant_is_relayed_unchanged", names)

    def test_ignoring_the_depth_cap_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_subagent_delegation import (
            IgnoresDepthCap,
        )

        names = self._bad_names(self._run(IgnoresDepthCap))
        self.assertIn(
            "test_a_request_past_the_depth_cap_is_declined_before_starting", names
        )

    def test_ignoring_cycles_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_subagent_delegation import (
            IgnoresCycles,
        )

        names = self._bad_names(self._run(IgnoresCycles))
        self.assertIn("test_a_cycle_is_declined_before_starting", names)

    def test_accepting_a_knob_it_cannot_honour_is_caught(self) -> None:
        """The failure the fail-before-start rule exists for."""
        from harness_sdk.conformance.noncompliant_subagent_delegation import (
            AcceptsThenIgnores,
        )

        names = self._bad_names(self._run(AcceptsThenIgnores))
        self.assertIn("test_an_unhonoured_knob_is_declined_before_starting", names)

    def test_losing_the_lineage_is_caught(self) -> None:
        """A child whose lineage does not grow makes every later depth check wrong."""
        from harness_sdk.conformance.noncompliant_subagent_delegation import (
            LosesLineage,
        )

        names = self._bad_names(self._run(LosesLineage))
        self.assertIn("test_the_lineage_grows_by_exactly_one", names)

    def test_the_reference_adapter_passes_everything(self) -> None:
        result = self._run(ReferenceSubagentDelegationAdapter)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])
        self.assertTrue(result.wasSuccessful())


if __name__ == "__main__":
    unittest.main()
