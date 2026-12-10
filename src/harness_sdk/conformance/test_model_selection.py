# mypy: disable-error-code="attr-defined,misc"
"""Conformance fixture for the typed model-selection contract."""

from __future__ import annotations

import inspect
import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import get_type_hints

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.substitution import model_selection as contract

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "instance-conformance"


def _identity(
    *,
    session_id: str | None = None,
    agent_id: str | None = None,
    subagent_id: str | None = None,
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        agent_id=agent_id,
        subagent_id=subagent_id,
    )


REQUIRED_BINDING_NAMES = (
    "AccessContext",
    "AttemptOutcome",
    "Availability",
    "AvailabilityState",
    "CatalogEntry",
    "CatalogQuery",
    "CatalogSnapshot",
    "ConfiguredCandidate",
    "ConfiguredCandidates",
    "Eligibility",
    "FailureCategory",
    "FallbackCandidate",
    "FallbackExhaustedError",
    "FallbackPlan",
    "InvalidSelectionRequestError",
    "InvocationTarget",
    "ModelCapabilities",
    "ModelDescriptor",
    "ModelLifecycle",
    "ModelLimits",
    "ModelPricing",
    "ModelReference",
    "ModelRequirements",
    "ModelResolution",
    "ModelSelectionError",
    "ModelSelectionProvider",
    "ModelSelector",
    "Modality",
    "NoEligibleModelError",
    "OutcomeReceipt",
    "OutcomeRejectedError",
    "PriceCeiling",
    "ReasoningDecision",
    "ReasoningEffort",
    "ReasoningProfile",
    "ReasoningRequest",
    "ReasoningSource",
    "ReasoningTransport",
    "RejectionReason",
    "ResolutionStatus",
    "SelectedModel",
    "SelectionAttempt",
    "SelectionDecision",
    "SelectionOrigin",
    "SelectionRequest",
    "SelectionScope",
    "SupportLevel",
    "UnsupportedReasoningError",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class ModelSelectionBindingTests(unittest.TestCase):
    """The module publishes the records that derive every operation."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing model-selection binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed model-selection binding not implemented")
    def test_model_reference_is_frozen(self) -> None:
        reference = contract.ModelReference(provider="provider-a", model="model-a")
        with self.assertRaises(FrozenInstanceError):
            reference.model = "other"

    @unittest.skipUnless(_BINDING_READY, "typed model-selection binding not implemented")
    def test_protocol_signatures_are_derived_and_not_thin(self) -> None:
        # The surface is now a core Protocol plus two extension Protocols, so the
        # operations are looked up across all three rather than on one class.
        providers = (
            contract.ModelSelectionProvider,
            contract.ModelFallbackProvider,
            contract.ModelReasoningProvider,
        )
        method_names = (
            "configured_candidates",
            "catalog",
            "resolve_model",
            "select_model",
            "plan_fallback",
            "report_outcome",
            "resolve_reasoning",
        )
        located = {
            name for provider in providers for name in vars(provider) if name in method_names
        }
        self.assertEqual(located, set(method_names))
        for name in method_names:
            method = next(
                getattr(provider, name)
                for provider in providers
                if name in vars(provider)
            )
            rendered = str(inspect.signature(method))
            hints = get_type_hints(method)
            self.assertNotIn("Any", rendered, name)
            self.assertNotIn("kwargs", rendered, name)
            self.assertNotIn("typing.Any", repr(hints), name)

    @unittest.skipUnless(_BINDING_READY, "typed model-selection binding not implemented")
    def test_identity_members_are_readable_and_not_settable(self) -> None:
        """The previous field names survive as read-only delegating properties, so
        nothing can set a session id independently of the identity it belongs to."""
        scope = contract.SelectionScope(
            identity=_identity(
                session_id="session-1",
                agent_id="agent-1",
                subagent_id="subagent-1",
            ),
            task_id="task-1",
            stage="reasoning",
        )
        self.assertEqual(scope.session_id, "session-1")
        self.assertEqual(scope.agent_id, "agent-1")
        self.assertEqual(scope.subagent_id, "subagent-1")
        self.assertEqual(scope.tenant_id, TENANT)
        self.assertEqual(scope.task_id, "task-1")
        self.assertEqual(scope.stage, "reasoning")

        # The contract-level fact: the delegate declares no setter. Asserted directly
        # because the *exception type* raised on assignment is not this contract's to
        # choose. This module's records are `slots=True`, and CPython 3.13's
        # `dataclasses` builds the frozen `__setattr__` before `slots=True` replaces the
        # class, so its closure names the pre-slots class and assigning any non-field
        # name raises `TypeError` from `super()` rather than `AttributeError`. That is
        # true of every slotted frozen record in this module, before this change and
        # after, so both are accepted rather than one being asserted as normative.
        self.assertIsNone(type(scope).session_id.fset)
        with self.assertRaises((AttributeError, TypeError)):
            scope.session_id = "other"


class CoreAndExtensionSplitTests(unittest.TestCase):
    """A harness may implement the core and only some extensions.

    These are the assertions that make partial implementation real rather than declared.
    Without them the split is three class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core. Nothing else."""

        def configured_candidates(self, scope):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def catalog(self, query):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def resolve_model(self, selector, scope):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def select_model(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    class _CoreAndFallback(_CoreOnly):
        def plan_fallback(self, request, attempts):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def report_outcome(self, attempt):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.ModelSelectionProvider)

    def test_core_only_does_not_satisfy_an_extension(self) -> None:
        """The load-bearing half. If an extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        for protocol in (
            contract.ModelFallbackProvider,
            contract.ModelReasoningProvider,
            contract.ModelCredentialsProvider,
        ):
            with self.subTest(extension=protocol.__name__):
                self.assertNotIsInstance(self._CoreOnly(), protocol)

    def test_an_extension_implementation_satisfies_core_and_that_extension_only(self) -> None:
        adapter = self._CoreAndFallback()
        self.assertIsInstance(adapter, contract.ModelSelectionProvider)
        self.assertIsInstance(adapter, contract.ModelFallbackProvider)
        self.assertNotIsInstance(adapter, contract.ModelReasoningProvider)
        self.assertNotIsInstance(adapter, contract.ModelCredentialsProvider)

    def test_the_descriptor_agrees_with_the_protocols(self) -> None:
        """The registry and the Protocols must tell the same story about a partial
        implementation, or a resolver and an isinstance check could disagree."""
        from harness_sdk.common.dimensions import Dimension
        from harness_sdk.common.resolution import (
            HarnessReference,
            InterfaceVersion,
            PluginDescriptor,
        )

        descriptor = PluginDescriptor(
            plugin_id="core-and-fallback",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.MODEL_SELECTION,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset(
                {
                    "configured_candidates",
                    "catalog",
                    "resolve_model",
                    "select_model",
                    "plan_fallback",
                    "report_outcome",
                }
            ),
        )
        self.assertEqual(descriptor.extensions, frozenset({"fallback"}))


class ModelSelectionConformance(ProviderConformanceMixin):
    """Behavioral obligations for one model-selection provider."""

    provider_protocol = getattr(contract, "ModelSelectionProvider", object)

    @staticmethod
    def sample_scope():
        return contract.SelectionScope(
            identity=_identity(
                session_id="session-1",
                agent_id="agent-1",
                subagent_id="subagent-1",
            ),
            task_id="task-1",
            stage="reasoning",
        )

    @staticmethod
    def entitled_access():
        return contract.AccessContext(
            subject="subject-1",
            tier="tier-advanced",
            entitlements=frozenset({"advanced-models"}),
        )

    @staticmethod
    def basic_access():
        return contract.AccessContext(subject="subject-1", tier="tier-basic")

    def request(
        self,
        requirements=None,
        *,
        access=None,
        requested=None,
        excluded=frozenset(),
    ):
        return contract.SelectionRequest(
            scope=self.sample_scope(),
            access=access or self.entitled_access(),
            requirements=requirements or contract.ModelRequirements(),
            requested=requested,
            excluded=excluded,
        )

    def tools_request(self):
        return self.request(
            contract.ModelRequirements(
                input_modalities=frozenset({contract.Modality.TEXT}),
                output_modalities=frozenset({contract.Modality.TEXT}),
                requires_tools=True,
                minimum_context_tokens=32_000,
                minimum_output_tokens=4_000,
                price_ceiling=contract.PriceCeiling(
                    currency="USD",
                    input_per_million=Decimal("3"),
                    output_per_million=Decimal("6"),
                ),
            )
        )

    def test_configured_order_and_inherited_origin_are_explicit(self) -> None:
        provider = self.make_provider()
        configured = provider.configured_candidates(self.sample_scope())

        self.assertEqual(configured.revision, "config-revision-1")
        self.assertIs(configured.primary.origin, contract.SelectionOrigin.GLOBAL)
        self.assertEqual(configured.primary.selector.value, "basic")
        self.assertEqual(
            tuple(item.selector.value for item in configured.fallbacks),
            ("capable", "reserve"),
        )
        selector_keys = (
            (
                configured.primary.selector.provider_hint,
                configured.primary.selector.value,
            ),
            *(
                (item.selector.provider_hint, item.selector.value)
                for item in configured.fallbacks
            ),
        )
        self.assertEqual(len(selector_keys), len(set(selector_keys)))

    def test_resolution_is_separate_from_entitlement(self) -> None:
        provider = self.make_provider()
        selector = contract.ModelSelector(value="reserve")
        resolution = provider.resolve_model(selector, self.sample_scope())
        snapshot = provider.catalog(
            contract.CatalogQuery(
                scope=self.sample_scope(),
                access=self.basic_access(),
                requirements=contract.ModelRequirements(),
            )
        )

        self.assertIs(resolution.status, contract.ResolutionStatus.RESOLVED)
        self.assertEqual(resolution.matched_alias, "reserve")
        self.assertEqual(resolution.descriptor.reference.model, "model-reserve")

        entry = next(
            item
            for item in snapshot.entries
            if item.descriptor.reference == resolution.descriptor.reference
        )
        self.assertFalse(entry.eligibility.entitled)
        self.assertFalse(entry.eligibility.eligible)
        self.assertIn(
            contract.RejectionReason.NOT_ENTITLED,
            entry.eligibility.reasons,
        )
        self.assertIs(entry.availability.state, contract.AvailabilityState.UNKNOWN)
        self.assertEqual(entry.descriptor.limits.context_tokens, 128_000)
        self.assertIs(
            entry.descriptor.capabilities.tools,
            contract.SupportLevel.SUPPORTED,
        )
        self.assertEqual(
            entry.descriptor.pricing.input_per_million,
            Decimal("2.5"),
        )

        ambiguous = provider.resolve_model(
            contract.ModelSelector(value="shared"),
            self.sample_scope(),
        )
        self.assertIs(ambiguous.status, contract.ResolutionStatus.AMBIGUOUS)
        self.assertEqual(len(ambiguous.alternatives), 2)

    def test_unknown_explicit_selector_is_not_silently_replaced(self) -> None:
        provider = self.make_provider()
        request = self.request(
            requested=contract.ModelSelector(value="unknown-selector")
        )

        with self.assertRaises(contract.NoEligibleModelError) as caught:
            provider.select_model(request)

        self.assertEqual(caught.exception.evaluations, ())

    def test_selection_honors_requirements_availability_and_order(self) -> None:
        provider = self.make_provider()
        decision = provider.select_model(self.tools_request())

        self.assertEqual(decision.selected.descriptor.reference.model, "model-capable")
        self.assertEqual(decision.selector.value, "capable")
        self.assertEqual(decision.candidate_index, 1)
        self.assertIs(decision.origin, contract.SelectionOrigin.GLOBAL)
        self.assertEqual(
            tuple(item.descriptor.reference.model for item in decision.considered),
            ("model-basic", "model-capable"),
        )
        self.assertFalse(decision.considered[0].eligibility.requirements_met)
        self.assertTrue(decision.considered[1].selectable)
        self.assertIsInstance(decision.selected.target, contract.InvocationTarget)

    def test_no_eligible_model_is_a_typed_failure(self) -> None:
        provider = self.make_provider()
        request = self.request(
            contract.ModelRequirements(
                requires_tools=True,
                minimum_context_tokens=1_000_000,
            )
        )

        with self.assertRaises(contract.NoEligibleModelError) as caught:
            provider.select_model(request)

        self.assertGreaterEqual(len(caught.exception.evaluations), 3)
        self.assertTrue(
            all(not item.selectable for item in caught.exception.evaluations)
        )

    def test_a_timeout_outcome_changes_subsequent_selection(self) -> None:
        provider = self.make_provider()
        request = self.tools_request()
        first = provider.select_model(request)
        occurred_at = datetime(2026, 8, 12, 12, 0, tzinfo=UTC)
        retry_at = occurred_at + timedelta(minutes=5)
        receipt = provider.report_outcome(
            contract.SelectionAttempt(
                selected=first.selected,
                catalog_revision=first.catalog_revision,
                occurred_at=occurred_at,
                outcome=contract.AttemptOutcome(
                    succeeded=False,
                    category=contract.FailureCategory.TIMEOUT,
                    retryable=True,
                    retry_at=retry_at,
                    detail="no response within the deadline",
                ),
            )
        )
        second = provider.select_model(request)

        self.assertIsNot(receipt.availability.state, contract.AvailabilityState.AVAILABLE)
        self.assertIs(receipt.availability.reason, contract.FailureCategory.TIMEOUT)
        self.assertNotEqual(
            second.selected.descriptor.reference,
            first.selected.descriptor.reference,
        )

    def test_outcome_changes_subsequent_availability_and_selection(self) -> None:
        provider = self.make_provider()
        request = self.tools_request()
        first = provider.select_model(request)
        occurred_at = datetime(2026, 8, 12, 12, 0, tzinfo=UTC)
        retry_at = occurred_at + timedelta(minutes=5)
        attempt = contract.SelectionAttempt(
            selected=first.selected,
            catalog_revision=first.catalog_revision,
            occurred_at=occurred_at,
            outcome=contract.AttemptOutcome(
                succeeded=False,
                category=contract.FailureCategory.RATE_LIMIT,
                retryable=True,
                retry_at=retry_at,
                detail="temporarily limited",
            ),
        )

        receipt = provider.report_outcome(attempt)
        second = provider.select_model(request)

        self.assertIs(
            receipt.availability.state,
            contract.AvailabilityState.COOLDOWN,
        )
        self.assertEqual(receipt.availability.retry_at, retry_at)
        self.assertEqual(second.selected.descriptor.reference.model, "model-reserve")
        capable_entry = next(
            item
            for item in second.considered
            if item.descriptor.reference.model == "model-capable"
        )
        self.assertIs(
            capable_entry.availability.state,
            contract.AvailabilityState.COOLDOWN,
        )

        success = replace(
            attempt,
            occurred_at=retry_at,
            outcome=contract.AttemptOutcome(succeeded=True),
        )
        cleared = provider.report_outcome(success)
        third = provider.select_model(request)
        self.assertIs(
            cleared.availability.state,
            contract.AvailabilityState.AVAILABLE,
        )
        self.assertEqual(third.selected.descriptor.reference.model, "model-capable")

    def test_fallback_excludes_attempted_targets_and_preserves_order(self) -> None:
        provider = self.make_provider()
        request = self.request()
        first = provider.select_model(request)
        attempt = contract.SelectionAttempt(
            selected=first.selected,
            catalog_revision=first.catalog_revision,
            occurred_at=datetime(2026, 8, 12, 12, 0, tzinfo=UTC),
            outcome=contract.AttemptOutcome(
                succeeded=False,
                category=contract.FailureCategory.SERVER,
                retryable=False,
                detail="server failure",
            ),
        )
        provider.report_outcome(attempt)

        plan = provider.plan_fallback(request, (attempt,))

        self.assertEqual(
            tuple(item.selected.descriptor.reference.model for item in plan.candidates),
            ("model-capable", "model-reserve"),
        )
        self.assertEqual(tuple(item.rank for item in plan.candidates), (0, 1))
        self.assertNotIn(
            first.selected.descriptor.reference,
            tuple(item.selected.descriptor.reference for item in plan.candidates),
        )

    def test_fallback_exhaustion_is_a_typed_failure(self) -> None:
        provider = self.make_provider()
        request = self.request()
        attempts = []
        for minute in range(3):
            decision = provider.select_model(request)
            attempt = contract.SelectionAttempt(
                selected=decision.selected,
                catalog_revision=decision.catalog_revision,
                occurred_at=datetime(
                    2026,
                    8,
                    12,
                    12,
                    minute,
                    tzinfo=UTC,
                ),
                outcome=contract.AttemptOutcome(
                    succeeded=False,
                    category=contract.FailureCategory.SERVER,
                ),
            )
            provider.report_outcome(attempt)
            attempts.append(attempt)

        with self.assertRaises(contract.FallbackExhaustedError) as caught:
            provider.plan_fallback(request, tuple(attempts))

        self.assertEqual(len(caught.exception.attempted), 3)

    def test_reasoning_is_resolved_against_the_selected_model(self) -> None:
        provider = self.make_provider()
        decision = provider.select_model(self.tools_request())
        resolved = provider.resolve_reasoning(
            decision,
            contract.ReasoningRequest(
                requested_effort=contract.ReasoningEffort.HIGH,
                required=True,
            ),
        )

        self.assertTrue(resolved.enabled)
        self.assertIs(resolved.effort, contract.ReasoningEffort.HIGH)
        self.assertEqual(resolved.transport_value, "intensive")
        self.assertIs(resolved.source, contract.ReasoningSource.REQUEST)

        with self.assertRaises(contract.UnsupportedReasoningError):
            provider.resolve_reasoning(
                decision,
                contract.ReasoningRequest(
                    requested_effort=contract.ReasoningEffort.XHIGH,
                    required=True,
                ),
            )


class _CompliantModelSelectionAdapter:
    """Deterministic in-memory implementation used to prove the fixture."""

    def __init__(self) -> None:
        self._observed_at = datetime(2026, 8, 12, 11, 0, tzinfo=UTC)
        self._descriptors = self._make_descriptors()
        self._availability = {
            descriptor.reference: contract.Availability(
                state=(
                    contract.AvailabilityState.UNKNOWN
                    if descriptor.reference.model == "model-reserve"
                    else contract.AvailabilityState.AVAILABLE
                ),
                observed_at=(
                    None
                    if descriptor.reference.model == "model-reserve"
                    else self._observed_at
                ),
            )
            for descriptor in self._descriptors
        }

    @staticmethod
    def _reasoning_profile(*, supported, default=None, labels=()):
        return contract.ReasoningProfile(
            support=(
                contract.SupportLevel.SUPPORTED
                if supported
                else contract.SupportLevel.UNSUPPORTED
            ),
            supported_efforts=frozenset(supported),
            default_effort=default,
            transport_labels=tuple(labels),
        )

    @classmethod
    def _make_descriptors(cls):
        text = frozenset({contract.Modality.TEXT})
        basic = contract.ModelDescriptor(
            reference=contract.ModelReference(
                provider="provider-a",
                model="model-basic",
            ),
            display_name="Basic model",
            aliases=("basic", "shared"),
            capabilities=contract.ModelCapabilities(
                input_modalities=text,
                output_modalities=text,
                tools=contract.SupportLevel.UNSUPPORTED,
                structured_output=contract.SupportLevel.UNKNOWN,
                reasoning=cls._reasoning_profile(supported=()),
            ),
            limits=contract.ModelLimits(
                context_tokens=8_000,
                max_input_tokens=6_000,
                max_output_tokens=2_000,
            ),
            pricing=contract.ModelPricing(
                currency="USD",
                input_per_million=Decimal("0.5"),
                output_per_million=Decimal("1"),
            ),
            lifecycle=contract.ModelLifecycle.STABLE,
        )
        capable = contract.ModelDescriptor(
            reference=contract.ModelReference(
                provider="provider-b",
                model="model-capable",
            ),
            display_name="Capable model",
            family="capable-family",
            aliases=("capable", "shared"),
            capabilities=contract.ModelCapabilities(
                input_modalities=text,
                output_modalities=text,
                tools=contract.SupportLevel.SUPPORTED,
                structured_output=contract.SupportLevel.SUPPORTED,
                reasoning=cls._reasoning_profile(
                    supported=(
                        contract.ReasoningEffort.LOW,
                        contract.ReasoningEffort.HIGH,
                    ),
                    default=contract.ReasoningEffort.LOW,
                    labels=(
                        contract.ReasoningTransport(
                            effort=contract.ReasoningEffort.LOW,
                            value="economical",
                        ),
                        contract.ReasoningTransport(
                            effort=contract.ReasoningEffort.HIGH,
                            value="intensive",
                        ),
                    ),
                ),
            ),
            limits=contract.ModelLimits(
                context_tokens=64_000,
                max_input_tokens=56_000,
                max_output_tokens=8_000,
            ),
            pricing=contract.ModelPricing(
                currency="USD",
                input_per_million=Decimal("1.5"),
                output_per_million=Decimal("4"),
                cache_read_per_million=Decimal("0.2"),
            ),
            lifecycle=contract.ModelLifecycle.STABLE,
        )
        reserve = contract.ModelDescriptor(
            reference=contract.ModelReference(
                provider="provider-c",
                model="model-reserve",
            ),
            display_name="Reserve model",
            aliases=("reserve",),
            capabilities=contract.ModelCapabilities(
                input_modalities=text,
                output_modalities=text,
                tools=contract.SupportLevel.SUPPORTED,
                structured_output=contract.SupportLevel.SUPPORTED,
                reasoning=cls._reasoning_profile(
                    supported=(contract.ReasoningEffort.LOW,),
                    default=contract.ReasoningEffort.LOW,
                ),
            ),
            limits=contract.ModelLimits(
                context_tokens=128_000,
                max_input_tokens=112_000,
                max_output_tokens=16_000,
            ),
            pricing=contract.ModelPricing(
                currency="USD",
                input_per_million=Decimal("2.5"),
                output_per_million=Decimal("5"),
            ),
            lifecycle=contract.ModelLifecycle.PREVIEW,
        )
        return (basic, capable, reserve)

    @staticmethod
    def _selector_key(selector):
        return (selector.provider_hint, selector.value)

    def configured_candidates(self, scope):
        return contract.ConfiguredCandidates(
            revision="config-revision-1",
            scope=scope,
            primary=contract.ConfiguredCandidate(
                selector=contract.ModelSelector(value="basic"),
                origin=contract.SelectionOrigin.GLOBAL,
            ),
            fallbacks=(
                contract.ConfiguredCandidate(
                    selector=contract.ModelSelector(value="capable"),
                    origin=contract.SelectionOrigin.GLOBAL,
                ),
                contract.ConfiguredCandidate(
                    selector=contract.ModelSelector(value="reserve"),
                    origin=contract.SelectionOrigin.GLOBAL,
                ),
            ),
        )

    def _resolution_matches(self, selector):
        matches = []
        for descriptor in self._descriptors:
            provider_matches = (
                selector.provider_hint is None
                or selector.provider_hint == descriptor.reference.provider
            )
            if not provider_matches:
                continue
            if (
                selector.value == descriptor.reference.model
                or selector.value in descriptor.aliases
            ):
                matches.append(descriptor)
        return tuple(matches)

    def resolve_model(self, selector, scope):
        del scope
        matches = self._resolution_matches(selector)
        if not matches:
            return contract.ModelResolution(
                selector=selector,
                status=contract.ResolutionStatus.UNKNOWN,
            )
        if len(matches) > 1:
            return contract.ModelResolution(
                selector=selector,
                status=contract.ResolutionStatus.AMBIGUOUS,
                alternatives=tuple(item.reference for item in matches),
            )
        descriptor = matches[0]
        return contract.ModelResolution(
            selector=selector,
            status=contract.ResolutionStatus.RESOLVED,
            descriptor=descriptor,
            matched_alias=(
                selector.value if selector.value in descriptor.aliases else None
            ),
        )

    @staticmethod
    def _append_reason(reasons, reason):
        if reason not in reasons:
            reasons.append(reason)

    def _evaluate(self, descriptor, query):
        requirements = query.requirements
        reasons = []
        entitled = (
            descriptor.reference.model != "model-reserve"
            or "advanced-models" in query.access.entitlements
        )
        if not entitled:
            self._append_reason(reasons, contract.RejectionReason.NOT_ENTITLED)

        requirements_met = True
        capabilities = descriptor.capabilities
        for required, supported in (
            (requirements.input_modalities, capabilities.input_modalities),
            (requirements.output_modalities, capabilities.output_modalities),
        ):
            if not required.issubset(supported):
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.CAPABILITY_UNSUPPORTED,
                )

        for required, support in (
            (requirements.requires_tools, capabilities.tools),
            (
                requirements.requires_structured_output,
                capabilities.structured_output,
            ),
            (requirements.requires_reasoning, capabilities.reasoning.support),
        ):
            if not required:
                continue
            if support is contract.SupportLevel.UNKNOWN:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.CAPABILITY_UNKNOWN,
                )
            elif support is contract.SupportLevel.UNSUPPORTED:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.CAPABILITY_UNSUPPORTED,
                )

        if requirements.minimum_context_tokens is not None:
            limit = descriptor.limits.context_tokens
            if limit is None:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.CONTEXT_LIMIT_UNKNOWN,
                )
            elif limit < requirements.minimum_context_tokens:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.CONTEXT_LIMIT_TOO_LOW,
                )

        if requirements.minimum_output_tokens is not None:
            limit = descriptor.limits.max_output_tokens
            if limit is None:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.OUTPUT_LIMIT_UNKNOWN,
                )
            elif limit < requirements.minimum_output_tokens:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.OUTPUT_LIMIT_TOO_LOW,
                )

        ceiling = requirements.price_ceiling
        if ceiling is not None:
            pricing = descriptor.pricing
            if pricing.currency != ceiling.currency:
                requirements_met = False
                self._append_reason(
                    reasons,
                    contract.RejectionReason.PRICE_UNKNOWN,
                )
            for maximum, actual in (
                (ceiling.input_per_million, pricing.input_per_million),
                (ceiling.output_per_million, pricing.output_per_million),
            ):
                if maximum is None:
                    continue
                if actual is None:
                    requirements_met = False
                    self._append_reason(
                        reasons,
                        contract.RejectionReason.PRICE_UNKNOWN,
                    )
                elif actual > maximum:
                    requirements_met = False
                    self._append_reason(
                        reasons,
                        contract.RejectionReason.PRICE_EXCEEDS_LIMIT,
                    )

        availability = self._availability[descriptor.reference]
        if (
            requirements.require_observed_available
            and availability.state is contract.AvailabilityState.UNKNOWN
        ):
            requirements_met = False
            self._append_reason(
                reasons,
                contract.RejectionReason.AVAILABILITY_UNOBSERVED,
            )

        lifecycle_allowed = (
            descriptor.lifecycle is not contract.ModelLifecycle.RETIRED
            and (
                descriptor.lifecycle is not contract.ModelLifecycle.DEPRECATED
                or requirements.allow_deprecated
            )
        )
        if descriptor.lifecycle is contract.ModelLifecycle.RETIRED:
            self._append_reason(reasons, contract.RejectionReason.RETIRED)
        elif (
            descriptor.lifecycle is contract.ModelLifecycle.DEPRECATED
            and not requirements.allow_deprecated
        ):
            self._append_reason(reasons, contract.RejectionReason.DEPRECATED)

        return contract.CatalogEntry(
            descriptor=descriptor,
            eligibility=contract.Eligibility(
                allowlisted=True,
                entitled=entitled,
                requirements_met=requirements_met,
                lifecycle_allowed=lifecycle_allowed,
                reasons=tuple(reasons),
            ),
            availability=availability,
        )

    def catalog(self, query):
        return contract.CatalogSnapshot(
            revision="catalog-revision-1",
            observed_at=self._observed_at,
            query=query,
            entries=tuple(
                self._evaluate(descriptor, query) for descriptor in self._descriptors
            ),
        )

    @staticmethod
    def _target(descriptor):
        return contract.InvocationTarget(
            provider_route=f"route-{descriptor.reference.provider}",
            model_route=f"target-{descriptor.reference.model}",
        )

    def _configured_chain(self, request):
        configured = self.configured_candidates(request.scope)
        chain = []
        if request.requested is not None:
            chain.append((request.requested, contract.SelectionOrigin.REQUEST))
        if configured.primary is not None:
            chain.append((configured.primary.selector, configured.primary.origin))
        chain.extend((item.selector, item.origin) for item in configured.fallbacks)

        seen = set()
        ordered = []
        for selector, origin in chain:
            key = self._selector_key(selector)
            if key in seen:
                continue
            seen.add(key)
            ordered.append((selector, origin))
        return tuple(ordered)

    def select_model(self, request):
        snapshot = self.catalog(
            contract.CatalogQuery(
                scope=request.scope,
                access=request.access,
                requirements=request.requirements,
            )
        )
        entries = {
            entry.descriptor.reference: entry for entry in snapshot.entries
        }
        considered = []
        for index, (selector, origin) in enumerate(self._configured_chain(request)):
            resolution = self.resolve_model(selector, request.scope)
            if resolution.status is not contract.ResolutionStatus.RESOLVED:
                if origin is contract.SelectionOrigin.REQUEST:
                    raise contract.NoEligibleModelError(tuple(considered))
                continue
            reference = resolution.descriptor.reference
            entry = entries[reference]
            considered.append(entry)
            if reference in request.excluded or not entry.selectable:
                continue
            return contract.SelectionDecision(
                request=request,
                selected=contract.SelectedModel(
                    descriptor=entry.descriptor,
                    target=self._target(entry.descriptor),
                ),
                selector=selector,
                origin=origin,
                candidate_index=index,
                catalog_revision=snapshot.revision,
                decided_at=snapshot.observed_at,
                considered=tuple(considered),
            )
        raise contract.NoEligibleModelError(tuple(considered))

    def plan_fallback(self, request, attempts):
        attempted = {
            attempt.selected.descriptor.reference for attempt in attempts
        } | set(request.excluded)
        snapshot = self.catalog(
            contract.CatalogQuery(
                scope=request.scope,
                access=request.access,
                requirements=request.requirements,
            )
        )
        entries = {
            entry.descriptor.reference: entry for entry in snapshot.entries
        }
        planned = []
        seen = set()
        for selector, origin in self._configured_chain(request):
            resolution = self.resolve_model(selector, request.scope)
            if resolution.status is not contract.ResolutionStatus.RESOLVED:
                continue
            reference = resolution.descriptor.reference
            if reference in attempted or reference in seen:
                continue
            entry = entries[reference]
            if not entry.selectable:
                continue
            seen.add(reference)
            planned.append(
                contract.FallbackCandidate(
                    selected=contract.SelectedModel(
                        descriptor=entry.descriptor,
                        target=self._target(entry.descriptor),
                    ),
                    selector=selector,
                    origin=origin,
                    rank=len(planned),
                )
            )
        if not planned:
            raise contract.FallbackExhaustedError(tuple(attempted))
        return contract.FallbackPlan(
            request=request,
            catalog_revision=snapshot.revision,
            generated_at=snapshot.observed_at,
            candidates=tuple(planned),
        )

    def report_outcome(self, attempt):
        reference = attempt.selected.descriptor.reference
        if reference not in self._availability:
            raise contract.OutcomeRejectedError("unknown selected model")
        outcome = attempt.outcome
        if outcome.succeeded:
            availability = contract.Availability(
                state=contract.AvailabilityState.AVAILABLE,
                observed_at=attempt.occurred_at,
            )
        elif outcome.retryable and outcome.retry_at is not None:
            availability = contract.Availability(
                state=contract.AvailabilityState.COOLDOWN,
                observed_at=attempt.occurred_at,
                retry_at=outcome.retry_at,
                reason=outcome.category,
                detail=outcome.detail,
            )
        else:
            availability = contract.Availability(
                state=contract.AvailabilityState.UNAVAILABLE,
                observed_at=attempt.occurred_at,
                reason=outcome.category,
                detail=outcome.detail,
            )
        self._availability[reference] = availability
        return contract.OutcomeReceipt(
            reference=reference,
            availability=availability,
            recorded_at=attempt.occurred_at,
        )

    def resolve_reasoning(self, selection, request):
        profile = selection.selected.descriptor.capabilities.reasoning
        if request.requested_effort is not None:
            effort = request.requested_effort
            source = contract.ReasoningSource.REQUEST
        elif request.scope_default is not None:
            effort = request.scope_default
            source = contract.ReasoningSource.SCOPE_DEFAULT
        elif profile.default_effort is not None:
            effort = profile.default_effort
            source = contract.ReasoningSource.MODEL_DEFAULT
        else:
            if request.required:
                raise contract.UnsupportedReasoningError(
                    selection.selected.descriptor.reference,
                    None,
                )
            return contract.ReasoningDecision(
                reference=selection.selected.descriptor.reference,
                enabled=False,
                effort=None,
                transport_value=None,
                source=contract.ReasoningSource.DISABLED,
            )

        if effort is contract.ReasoningEffort.OFF:
            return contract.ReasoningDecision(
                reference=selection.selected.descriptor.reference,
                enabled=False,
                effort=None,
                transport_value=None,
                source=contract.ReasoningSource.DISABLED,
            )
        if (
            profile.support is not contract.SupportLevel.SUPPORTED
            or effort not in profile.supported_efforts
        ):
            raise contract.UnsupportedReasoningError(
                selection.selected.descriptor.reference,
                effort,
            )
        labels = {item.effort: item.value for item in profile.transport_labels}
        return contract.ReasoningDecision(
            reference=selection.selected.descriptor.reference,
            enabled=True,
            effort=effort,
            transport_value=labels.get(effort, effort.value),
            source=source,
        )


@unittest.skipUnless(_BINDING_READY, "typed model-selection binding not implemented")
class CompliantModelSelectionConformance(
    ModelSelectionConformance,
    unittest.TestCase,
):
    """Runs the fixture against the compliant in-memory adapter."""

    def make_provider(self):
        return _CompliantModelSelectionAdapter()


@unittest.skipUnless(_BINDING_READY, "typed model-selection binding not implemented")
class _NonComplianceIsCaught(unittest.TestCase):
    """The fixture rejects a provider that suppresses entitlement rejection."""

    def test_fixture_rejects_entitlement_blind_catalog(self) -> None:
        from harness_sdk.conformance.noncompliant_model_selection import (
            NonCompliantModelSelectionAdapter,
        )

        class _Check(ModelSelectionConformance, unittest.TestCase):
            def make_provider(self):
                return NonCompliantModelSelectionAdapter(
                    _CompliantModelSelectionAdapter()
                )

        result = run_conformance_case(_Check)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertGreaterEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_resolution_is_separate_from_entitlement"
                )
                for test_id in failed_test_ids
            )
        )


if __name__ == "__main__":
    unittest.main()
