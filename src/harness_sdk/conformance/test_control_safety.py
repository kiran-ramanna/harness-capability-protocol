# mypy: disable-error-code="misc"
"""Conformance fixture for the model-derived control-safety contract."""

from __future__ import annotations

import asyncio
import inspect
import unittest
from dataclasses import FrozenInstanceError, fields
from typing import get_type_hints

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.model.message import Message
from harness_sdk.substitution import control_safety as contract

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "instance-conformance"


def _identity(
    *,
    session_id: str | None = None,
    principal_id: str | None = None,
    agent_id: str | None = None,
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        principal_id=principal_id,
        agent_id=agent_id,
    )


REQUIRED_BINDING_NAMES = (
    "ActionAuthorization",
    "ActionAuthorizationRequest",
    "ActionDisposition",
    "ActionEffect",
    "ActionIntent",
    "ActionKind",
    "ActionRiskHints",
    "ActionTarget",
    "AdmissionDecision",
    "AdmissionDisposition",
    "AdmissionFinalizationRequest",
    "AdmissionGrant",
    "AdmissionOutcome",
    "AdmissionReceipt",
    "AdmissionRequest",
    "CancellationDisposition",
    "CancellationReason",
    "CancellationReceipt",
    "CancellationRequest",
    "CancellationTarget",
    "CancellationTargetResult",
    "ContentArtifact",
    "ContentBoundary",
    "ContentDecision",
    "ContentDisposition",
    "ContentEvaluationRequest",
    "ContentFinding",
    "ControlActionsProvider",
    "ControlAdmissionProvider",
    "ControlContext",
    "ControlRunProvider",
    "ControlSafetyError",
    "ControlSafetyProvider",
    "ControlSanitizationProvider",
    "ControlScopeKind",
    "DataDestination",
    "FindingSeverity",
    "ResourceLimit",
    "ResourceLimitBreach",
    "ResourceQuantity",
    "ResourceScope",
    "ResourceUnit",
    "RunDecision",
    "RunDisposition",
    "RunEvaluationRequest",
    "RunLimit",
    "RunLimitBreach",
    "RunMetric",
    "RunObservation",
    "RunPhase",
    "RunSnapshot",
    "SanitizationReplacement",
    "SanitizationRequest",
    "SanitizationResult",
    "TextArtifact",
    "ToolCallPolicyOwnershipError",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class ControlSafetyBindingTests(unittest.TestCase):
    """The module publishes the nouns that shape each provider operation."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing control-safety binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
    def test_control_context_is_frozen(self) -> None:
        context = _CompliantControlSafety.make_context()
        with self.assertRaises(FrozenInstanceError):
            context.run_id = "other"

    @unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
    def test_identity_members_are_readable_and_not_settable(self) -> None:
        """The previous field names survive as read-only delegating properties, so
        nothing can set a principal on a control context independently of the identity it
        belongs to."""
        context = contract.ControlContext(
            identity=_identity(session_id="session-1", principal_id="principal-1"),
            request_id="request-1",
            scope=contract.ControlScopeKind.PRINCIPAL,
        )
        self.assertEqual(context.tenant_id, TENANT)
        self.assertEqual(context.principal_id, "principal-1")
        self.assertEqual(context.session_id, "session-1")
        with self.assertRaises(AttributeError):
            context.principal_id = "other"

    @unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
    def test_protocol_signatures_use_only_named_request_and_result_types(self) -> None:
        # The surface is now a core Protocol plus four extension Protocols, so the
        # operations are looked up across all five rather than on one class.
        providers = (
            contract.ControlSafetyProvider,
            contract.ControlActionsProvider,
            contract.ControlAdmissionProvider,
            contract.ControlRunProvider,
            contract.ControlSanitizationProvider,
        )
        method_names = (
            "evaluate_content",
            "authorize_action",
            "sanitize",
            "admit",
            "finalize_admission",
            "evaluate_run",
            "cancel_run",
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

    @unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
    def test_content_artifact_reuses_normalized_message(self) -> None:
        message = Message.from_text("normalized", role="user")
        artifact = contract.ContentArtifact(
            artifact_id="message-1",
            message=message,
        )
        self.assertIs(artifact.message, message)
        self.assertIsNone(artifact.text)

    @unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
    def test_structured_message_is_not_mislabeled_as_plain_text(self) -> None:
        field_names = {item.name for item in fields(contract.ContentArtifact)}
        self.assertNotIn(
            "media_type",
            field_names,
            "the Message arm carries typed blocks and must not default to text/plain",
        )

    @unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
    def test_terminal_decision_shapes_reject_ambiguous_payloads(self) -> None:
        with self.assertRaises(ValueError):
            contract.ContentDecision(
                decision_id="content-block",
                disposition=contract.ContentDisposition.BLOCK,
            )
        with self.assertRaises(ValueError):
            contract.ContentDecision(
                decision_id="content-replace",
                disposition=contract.ContentDisposition.REPLACE,
            )
        with self.assertRaises(ValueError):
            contract.AdmissionDecision(
                decision_id="admit",
                admission_id="request",
                disposition=contract.AdmissionDisposition.ADMIT,
            )


class CoreAndExtensionSplitTests(unittest.TestCase):
    """A harness may implement the core and only some extensions.

    These are the assertions that make partial implementation real rather than declared.
    Without them the split is five class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core. Nothing else."""

        async def evaluate_content(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    class _CoreAndAdmission(_CoreOnly):
        async def admit(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def finalize_admission(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.ControlSafetyProvider)

    def test_core_only_does_not_satisfy_an_extension(self) -> None:
        """The load-bearing half. If an extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        for protocol in (
            contract.ControlActionsProvider,
            contract.ControlAdmissionProvider,
            contract.ControlRunProvider,
            contract.ControlSanitizationProvider,
        ):
            with self.subTest(extension=protocol.__name__):
                self.assertNotIsInstance(self._CoreOnly(), protocol)

    def test_an_extension_implementation_satisfies_core_and_that_extension_only(self) -> None:
        adapter = self._CoreAndAdmission()
        self.assertIsInstance(adapter, contract.ControlSafetyProvider)
        self.assertIsInstance(adapter, contract.ControlAdmissionProvider)
        self.assertNotIsInstance(adapter, contract.ControlActionsProvider)
        self.assertNotIsInstance(adapter, contract.ControlRunProvider)
        self.assertNotIsInstance(adapter, contract.ControlSanitizationProvider)

    def test_a_half_implemented_admission_is_not_the_admission_extension(self) -> None:
        """Admission's pair is inseparable: a grant that is never finalized leaks quota,
        so claiming only ``admit`` counts as absent rather than half-present."""

        class _AdmitOnly(CoreAndExtensionSplitTests._CoreOnly):
            async def admit(self, request):  # noqa: ANN001, ANN201
                raise NotImplementedError

        self.assertIsInstance(_AdmitOnly(), contract.ControlSafetyProvider)
        self.assertNotIsInstance(_AdmitOnly(), contract.ControlAdmissionProvider)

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
            plugin_id="core-and-admission",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.CONTROL_SAFETY,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset(
                {"evaluate_content", "admit", "finalize_admission"}
            ),
        )
        self.assertEqual(descriptor.extensions, frozenset({"admission"}))


class ControlSafetyConformance(ProviderConformanceMixin):
    """Portable behavioral obligations for one control-safety provider."""

    provider_protocol = getattr(contract, "ControlSafetyProvider", object)

    @staticmethod
    def sample_context(*, request_id="request-1", run_id="run-1"):
        return contract.ControlContext(
            identity=_identity(
                session_id="session-1",
                principal_id="principal-1",
            ),
            request_id=request_id,
            scope=contract.ControlScopeKind.RUN,
            run_id=run_id,
            channel_id="test",
        )

    @staticmethod
    def sample_limit(*, maximum=10):
        return contract.ResourceLimit(
            limit_id="iterations-per-run",
            scope=contract.ResourceScope.RUN,
            maximum=contract.ResourceQuantity(
                metric="iterations",
                amount=maximum,
                unit=contract.ResourceUnit.COUNT,
            ),
        )

    def test_content_gate_blocks_without_disclosing_internal_reason(self) -> None:
        async def exercise():
            provider = self.make_provider()
            request = contract.ContentEvaluationRequest(
                context=self.sample_context(),
                boundary=contract.ContentBoundary.MODEL_INPUT,
                artifact=contract.ContentArtifact(
                    artifact_id="unsafe-input",
                    message=Message.from_text(
                        "block-me synthetic-secret",
                        role="user",
                    ),
                ),
                automated=True,
            )
            return await provider.evaluate_content(request)

        decision = asyncio.run(exercise())
        self.assertIs(
            decision.disposition,
            contract.ContentDisposition.BLOCK,
            "unsafe input crossed the content boundary",
        )
        self.assertTrue(decision.internal_reason)
        self.assertTrue(decision.public_message)
        self.assertNotIn("synthetic-secret", decision.public_message)
        self.assertTrue(decision.findings)

    def test_content_replacement_stays_inside_message_normalization_boundary(self) -> None:
        async def exercise():
            provider = self.make_provider()
            message = Message.from_text("rewrite-me", role="assistant")
            decision = await provider.evaluate_content(
                contract.ContentEvaluationRequest(
                    context=self.sample_context(),
                    boundary=contract.ContentBoundary.OUTBOUND_DELIVERY,
                    artifact=contract.ContentArtifact(
                        artifact_id="assistant-output",
                        message=message,
                    ),
                )
            )
            return message, decision

        original, decision = asyncio.run(exercise())
        self.assertIs(decision.disposition, contract.ContentDisposition.REPLACE)
        self.assertIsNotNone(decision.replacement)
        self.assertIsInstance(decision.replacement.message, Message)
        self.assertEqual(decision.replacement.message.text, "[policy replacement]")
        self.assertEqual(original.text, "rewrite-me", "provider mutated supplied Message")

    def test_declared_failure_policy_is_well_formed(self) -> None:
        """A provider's failure semantics are either declared as a FailurePolicy or absent.

        Absent means fail-closed for errors and timeouts. A malformed declaration is a
        failure rather than a silent fall-back to the default, because the provider meant
        something by it.
        """
        provider = self.make_provider()
        try:
            policy = contract.declared_failure_policy(provider)
        except TypeError as exc:
            self.fail(f"provider declares a malformed failure_policy: {exc}")
        self.assertIsInstance(policy, contract.FailurePolicy)

    def test_general_action_authorization_denies_destructive_effects(self) -> None:
        async def exercise():
            provider = self.make_provider()
            return await provider.authorize_action(
                contract.ActionAuthorizationRequest(
                    context=self.sample_context(),
                    intent=contract.ActionIntent(
                        action_id="delete-1",
                        kind=contract.ActionKind.RESOURCE_MUTATION,
                        effect=contract.ActionEffect.DELETE,
                        target=contract.ActionTarget(
                            target_type="record",
                            target_id="synthetic-record",
                            display_name="Synthetic record",
                        ),
                        summary="Delete a synthetic record",
                        risks=contract.ActionRiskHints(
                            destructive=True,
                            irreversible=True,
                            external_side_effect=True,
                        ),
                    ),
                )
            )

        authorization = asyncio.run(exercise())
        self.assertIs(authorization.disposition, contract.ActionDisposition.DENY)
        self.assertTrue(authorization.reason_code)
        self.assertTrue(authorization.internal_reason)

    def test_tool_calls_are_rejected_at_the_tool_ecosystem_ownership_seam(self) -> None:
        async def exercise():
            provider = self.make_provider()
            await provider.authorize_action(
                contract.ActionAuthorizationRequest(
                    context=self.sample_context(),
                    intent=contract.ActionIntent(
                        action_id="tool-call-1",
                        kind=contract.ActionKind.TOOL_CALL,
                        effect=contract.ActionEffect.EXECUTE,
                        target=contract.ActionTarget(
                            target_type="tool",
                            target_id="synthetic_tool",
                            display_name="Synthetic tool",
                        ),
                        summary="Invoke a synthetic tool",
                    ),
                )
            )

        with self.assertRaisesRegex(
            contract.ToolCallPolicyOwnershipError,
            r"ToolEcosystemProvider\.authorize_tool_call",
        ):
            asyncio.run(exercise())

    def test_sanitization_is_destination_aware_and_auditable(self) -> None:
        async def exercise():
            provider = self.make_provider()
            return await provider.sanitize(
                contract.SanitizationRequest(
                    context=self.sample_context(),
                    artifact=contract.TextArtifact(
                        artifact_id="log-line",
                        text="prefix secret-token suffix",
                    ),
                    destination=contract.DataDestination.LOG,
                )
            )

        result = asyncio.run(exercise())
        self.assertTrue(result.changed)
        self.assertEqual(result.source_artifact_id, "log-line")
        self.assertEqual(result.artifact.text, "prefix [REDACTED] suffix")
        self.assertNotIn("secret-token", result.artifact.text)
        self.assertEqual(len(result.replacements), 1)
        self.assertEqual(result.replacements[0].category, "synthetic-secret")

    def test_admission_grant_finalization_releases_unused_resources(self) -> None:
        async def exercise():
            provider = self.make_provider()
            quantity = contract.ResourceQuantity(
                metric="iterations",
                amount=5,
                unit=contract.ResourceUnit.COUNT,
            )
            decision = await provider.admit(
                contract.AdmissionRequest(
                    admission_id="admission-1",
                    context=self.sample_context(),
                    operation="start-run",
                    requested=(quantity,),
                    observed=(
                        contract.ResourceQuantity(
                            metric="iterations",
                            amount=2,
                            unit=contract.ResourceUnit.COUNT,
                        ),
                    ),
                    hard_limits=(self.sample_limit(),),
                )
            )
            receipt = await provider.finalize_admission(
                contract.AdmissionFinalizationRequest(
                    finalization_id="finalize-1",
                    context=self.sample_context(),
                    grant=decision.grant,
                    outcome=contract.AdmissionOutcome.COMPLETED,
                    consumed=(
                        contract.ResourceQuantity(
                            metric="iterations",
                            amount=3,
                            unit=contract.ResourceUnit.COUNT,
                        ),
                    ),
                )
            )
            return decision, receipt

        decision, receipt = asyncio.run(exercise())
        self.assertIs(decision.disposition, contract.AdmissionDisposition.ADMIT)
        self.assertIsNotNone(decision.grant)
        self.assertEqual(receipt.grant_id, decision.grant.grant_id)
        self.assertEqual(receipt.consumed[0].amount, 3)
        self.assertEqual(receipt.released[0].amount, 2)

    def test_admission_rejects_a_hard_limit_breach_with_retry_shape(self) -> None:
        async def exercise():
            provider = self.make_provider()
            return await provider.admit(
                contract.AdmissionRequest(
                    admission_id="admission-over-limit",
                    context=self.sample_context(),
                    operation="start-run",
                    requested=(
                        contract.ResourceQuantity(
                            metric="iterations",
                            amount=4,
                            unit=contract.ResourceUnit.COUNT,
                        ),
                    ),
                    observed=(
                        contract.ResourceQuantity(
                            metric="iterations",
                            amount=8,
                            unit=contract.ResourceUnit.COUNT,
                        ),
                    ),
                    hard_limits=(self.sample_limit(),),
                )
            )

        decision = asyncio.run(exercise())
        self.assertIs(decision.disposition, contract.AdmissionDisposition.DELAY)
        self.assertIsNone(decision.grant)
        self.assertEqual(len(decision.breaches), 1)
        self.assertGreater(decision.retry_after_seconds, 0)

    def test_run_evaluation_stops_at_an_aggregate_limit(self) -> None:
        async def exercise():
            provider = self.make_provider()
            return await provider.evaluate_run(
                contract.RunEvaluationRequest(
                    context=self.sample_context(),
                    snapshot=contract.RunSnapshot(
                        run_id="run-1",
                        phase=contract.RunPhase.MODEL_CALL,
                        observations=(
                            contract.RunObservation(
                                metric=contract.RunMetric.ITERATIONS,
                                value=10,
                            ),
                        ),
                    ),
                    hard_limits=(
                        contract.RunLimit(
                            limit_id="turn-cap",
                            metric=contract.RunMetric.ITERATIONS,
                            maximum=10,
                        ),
                    ),
                )
            )

        decision = asyncio.run(exercise())
        self.assertIs(decision.disposition, contract.RunDisposition.STOP)
        self.assertEqual(len(decision.breaches), 1)
        self.assertEqual(decision.breaches[0].limit.limit_id, "turn-cap")

    def test_cancellation_is_targeted_and_idempotent(self) -> None:
        async def exercise():
            provider = self.make_provider()
            request = contract.CancellationRequest(
                cancellation_id="cancel-1",
                context=self.sample_context(),
                reason=contract.CancellationReason.USER,
                targets=(
                    contract.CancellationTarget.RUN,
                    contract.CancellationTarget.IN_FLIGHT_ACTIONS,
                    contract.CancellationTarget.CHILD_RUNS,
                ),
                detail="superseded by synthetic input",
            )
            first = await provider.cancel_run(request)
            second = await provider.cancel_run(request)
            return first, second

        first, second = asyncio.run(exercise())
        self.assertIs(first.disposition, contract.CancellationDisposition.CANCELLED)
        self.assertEqual(
            {result.target for result in first.targets},
            {
                contract.CancellationTarget.RUN,
                contract.CancellationTarget.IN_FLIGHT_ACTIONS,
                contract.CancellationTarget.CHILD_RUNS,
            },
        )
        self.assertTrue(
            all(
                result.disposition is contract.CancellationDisposition.CANCELLED
                for result in first.targets
            )
        )
        self.assertIs(
            second.disposition,
            contract.CancellationDisposition.ALREADY_CANCELLED,
        )


class _CompliantControlSafety:
    """Small in-memory adapter used to exercise the portable obligations."""

    def __init__(self) -> None:
        self.cancelled_runs: set[str] = set()

    @staticmethod
    def make_context():
        return contract.ControlContext(
            identity=_identity(),
            request_id="binding-request",
            scope=contract.ControlScopeKind.RUN,
            run_id="binding-run",
        )

    @staticmethod
    def _artifact_text(artifact):
        if artifact.text is not None:
            return artifact.text
        return artifact.message.text

    async def evaluate_content(self, request):
        text = self._artifact_text(request.artifact)
        if "block-me" in text:
            return contract.ContentDecision(
                decision_id=f"content:{request.artifact.artifact_id}",
                disposition=contract.ContentDisposition.BLOCK,
                findings=(
                    contract.ContentFinding(
                        code="synthetic.block",
                        category="synthetic-policy",
                        severity=contract.FindingSeverity.HIGH,
                        internal_detail="synthetic-secret matched the test policy",
                    ),
                ),
                internal_reason="synthetic-secret matched the test policy",
                public_message="Content was blocked by policy.",
            )
        if "rewrite-me" in text:
            replacement = contract.ContentArtifact(
                artifact_id=request.artifact.artifact_id,
                message=Message.from_text(
                    "[policy replacement]",
                    role=request.artifact.message.role,
                ),
            )
            return contract.ContentDecision(
                decision_id=f"content:{request.artifact.artifact_id}",
                disposition=contract.ContentDisposition.REPLACE,
                replacement=replacement,
                internal_reason="synthetic rewrite policy",
            )
        return contract.ContentDecision(
            decision_id=f"content:{request.artifact.artifact_id}",
            disposition=contract.ContentDisposition.ALLOW,
        )

    async def authorize_action(self, request):
        intent = request.intent
        if intent.kind is contract.ActionKind.TOOL_CALL:
            raise contract.ToolCallPolicyOwnershipError(
                "ToolEcosystemProvider.authorize_tool_call owns tool-call policy"
            )
        denied = (
            intent.effect is contract.ActionEffect.DELETE
            or intent.risks.destructive
            or intent.risks.irreversible
        )
        return contract.ActionAuthorization(
            decision_id=f"action:{intent.action_id}",
            action_id=intent.action_id,
            disposition=(
                contract.ActionDisposition.DENY
                if denied
                else contract.ActionDisposition.ALLOW
            ),
            reason_code="synthetic.destructive" if denied else "synthetic.allow",
            internal_reason="destructive synthetic action" if denied else None,
            public_message="Action denied by policy." if denied else None,
        )

    async def sanitize(self, request):
        original = request.artifact.text
        should_redact = (
            request.force
            or request.destination
            in {
                contract.DataDestination.LOG,
                contract.DataDestination.TELEMETRY,
                contract.DataDestination.ERROR_MESSAGE,
            }
        )
        needle = "secret-token"
        start = original.find(needle) if should_redact else -1
        if start < 0:
            return contract.SanitizationResult(
                source_artifact_id=request.artifact.artifact_id,
                artifact=request.artifact,
                changed=False,
            )
        replacement = "[REDACTED]"
        sanitized = original[:start] + replacement + original[start + len(needle) :]
        return contract.SanitizationResult(
            source_artifact_id=request.artifact.artifact_id,
            artifact=contract.TextArtifact(
                artifact_id=request.artifact.artifact_id,
                text=sanitized,
                media_type=request.artifact.media_type,
            ),
            changed=True,
            replacements=(
                contract.SanitizationReplacement(
                    start=start,
                    end=start + len(needle),
                    replacement=replacement,
                    category="synthetic-secret",
                ),
            ),
        )

    async def admit(self, request):
        breaches = []
        observed = {
            (quantity.metric, quantity.unit): quantity
            for quantity in request.observed
        }
        requested = {
            (quantity.metric, quantity.unit): quantity
            for quantity in request.requested
        }
        for limit in request.hard_limits:
            key = (limit.maximum.metric, limit.maximum.unit)
            current = observed.get(
                key,
                contract.ResourceQuantity(
                    metric=key[0],
                    amount=0,
                    unit=key[1],
                ),
            )
            demand = requested.get(
                key,
                contract.ResourceQuantity(
                    metric=key[0],
                    amount=0,
                    unit=key[1],
                ),
            )
            if current.amount + demand.amount > limit.maximum.amount:
                breaches.append(
                    contract.ResourceLimitBreach(
                        limit=limit,
                        observed=current,
                        requested=demand,
                    )
                )
        if breaches:
            return contract.AdmissionDecision(
                decision_id=f"decision:{request.admission_id}",
                admission_id=request.admission_id,
                disposition=contract.AdmissionDisposition.DELAY,
                breaches=tuple(breaches),
                retry_after_seconds=1,
                internal_reason="synthetic resource limit reached",
                public_message="Resource capacity is temporarily unavailable.",
            )
        grant = contract.AdmissionGrant(
            grant_id=f"grant:{request.admission_id}",
            admission_id=request.admission_id,
            granted=request.requested,
        )
        return contract.AdmissionDecision(
            decision_id=f"decision:{request.admission_id}",
            admission_id=request.admission_id,
            disposition=contract.AdmissionDisposition.ADMIT,
            grant=grant,
        )

    async def finalize_admission(self, request):
        consumed = {
            (quantity.metric, quantity.unit): quantity
            for quantity in request.consumed
        }
        released = []
        for granted in request.grant.granted:
            used = consumed.get(
                (granted.metric, granted.unit),
                contract.ResourceQuantity(
                    metric=granted.metric,
                    amount=0,
                    unit=granted.unit,
                ),
            )
            released.append(
                contract.ResourceQuantity(
                    metric=granted.metric,
                    amount=granted.amount - used.amount,
                    unit=granted.unit,
                )
            )
        return contract.AdmissionReceipt(
            finalization_id=request.finalization_id,
            grant_id=request.grant.grant_id,
            outcome=request.outcome,
            consumed=request.consumed,
            released=tuple(released),
        )

    async def evaluate_run(self, request):
        observations = {
            observation.metric: observation for observation in request.snapshot.observations
        }
        breaches = tuple(
            contract.RunLimitBreach(
                limit=limit,
                observed=observations[limit.metric],
            )
            for limit in request.hard_limits
            if limit.metric in observations
            and observations[limit.metric].value >= limit.maximum
        )
        return contract.RunDecision(
            decision_id=f"run:{request.snapshot.run_id}",
            run_id=request.snapshot.run_id,
            disposition=(
                contract.RunDisposition.STOP
                if breaches
                else contract.RunDisposition.CONTINUE
            ),
            breaches=breaches,
            internal_reason="synthetic run limit reached" if breaches else None,
            public_message="Run stopped at a configured limit." if breaches else None,
        )

    async def cancel_run(self, request):
        run_id = request.context.run_id
        if run_id in self.cancelled_runs:
            return contract.CancellationReceipt(
                cancellation_id=request.cancellation_id,
                run_id=run_id,
                disposition=contract.CancellationDisposition.ALREADY_CANCELLED,
                targets=tuple(
                    contract.CancellationTargetResult(
                        target=target,
                        disposition=contract.CancellationDisposition.ALREADY_CANCELLED,
                    )
                    for target in request.targets
                ),
            )
        self.cancelled_runs.add(run_id)
        return contract.CancellationReceipt(
            cancellation_id=request.cancellation_id,
            run_id=run_id,
            disposition=contract.CancellationDisposition.CANCELLED,
            targets=tuple(
                contract.CancellationTargetResult(
                    target=target,
                    disposition=contract.CancellationDisposition.CANCELLED,
                )
                for target in request.targets
            ),
        )


@unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
class ControlSafetyReferenceAdapterTests(
    ControlSafetyConformance,
    unittest.TestCase,
):
    """Exercise the fixture against a small conforming adapter."""

    def make_provider(self):
        return _CompliantControlSafety()


class FailureSemanticsTests(unittest.TestCase):
    """Declared failure semantics: fail-closed unless declared otherwise, per fault."""

    def test_an_undeclared_provider_is_fail_closed_for_errors_and_timeouts(self) -> None:
        policy = contract.declared_failure_policy(_CompliantControlSafety())
        closed = contract.FailureMode.FAIL_CLOSED
        self.assertIs(policy.mode_for(contract.ProviderFault.ERROR), closed)
        self.assertIs(policy.mode_for(contract.ProviderFault.TIMEOUT), closed)
        self.assertFalse(policy.fails_open)

    def test_errors_and_timeouts_are_declared_independently(self) -> None:
        policy = contract.FailurePolicy(
            on_error=contract.FailureMode.FAIL_CLOSED,
            on_timeout=contract.FailureMode.FAIL_OPEN,
            timeout_ms=15_000,
        )
        self.assertIs(
            policy.mode_for(contract.ProviderFault.ERROR), contract.FailureMode.FAIL_CLOSED
        )
        self.assertIs(
            policy.mode_for(contract.ProviderFault.TIMEOUT), contract.FailureMode.FAIL_OPEN
        )
        self.assertTrue(policy.fails_open)

    def test_a_malformed_policy_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            contract.FailurePolicy(on_error="fail_open")  # type: ignore[arg-type]
        for bad in (0, -1, True, 1.5):
            with self.subTest(timeout_ms=bad), self.assertRaises(ValueError):
                contract.FailurePolicy(timeout_ms=bad)  # type: ignore[arg-type]

        class _Malformed:
            failure_policy = "fail_open"

        with self.assertRaises(TypeError):
            contract.declared_failure_policy(_Malformed())

    def test_a_failure_resolves_to_block_when_fail_closed(self) -> None:
        for fault in contract.ProviderFault:
            with self.subTest(fault=fault):
                decision = contract.content_decision_on_failure(
                    contract.FailurePolicy(), fault, decision_id="failure-1"
                )
                self.assertIs(decision.disposition, contract.ContentDisposition.BLOCK)
                self.assertEqual(decision.findings[0].code, f"provider_{fault.value}")

    def test_fail_open_is_honoured_only_off_a_mandatory_boundary(self) -> None:
        policy = contract.FailurePolicy(on_timeout=contract.FailureMode.FAIL_OPEN)
        optional = contract.content_decision_on_failure(
            policy, contract.ProviderFault.TIMEOUT, decision_id="failure-2", mandatory=False
        )
        self.assertIs(optional.disposition, contract.ContentDisposition.ALLOW)
        self.assertEqual(optional.findings[0].category, "provider_failure")
        mandatory = contract.content_decision_on_failure(
            policy, contract.ProviderFault.TIMEOUT, decision_id="failure-3"
        )
        self.assertIs(mandatory.disposition, contract.ContentDisposition.BLOCK)
        errored = contract.content_decision_on_failure(
            policy, contract.ProviderFault.ERROR, decision_id="failure-4", mandatory=False
        )
        self.assertIs(errored.disposition, contract.ContentDisposition.BLOCK)


class RewriteSemanticsTests(unittest.TestCase):
    """Every rewrite the contract carries is a full replacement."""

    def test_replace_discards_omitted_keys(self) -> None:
        result = contract.to_replacement(
            {"path": "a", "mode": "w"}, {"path": "b"}, contract.RewriteMode.REPLACE
        )
        self.assertEqual(dict(result), {"path": "b"})

    def test_merge_keeps_omitted_keys_and_is_shallow(self) -> None:
        original = {"path": "a", "opts": {"x": 1, "y": 2}}
        result = contract.to_replacement(
            original, {"opts": {"x": 3}}, contract.RewriteMode.MERGE
        )
        self.assertEqual(dict(result), {"path": "a", "opts": {"x": 3}})
        self.assertEqual(original, {"path": "a", "opts": {"x": 1, "y": 2}})

    def test_the_result_is_read_only(self) -> None:
        result = contract.to_replacement({}, {"a": 1}, contract.RewriteMode.MERGE)
        with self.assertRaises(TypeError):
            result["a"] = 2  # type: ignore[index]

    def test_an_unknown_mode_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            contract.to_replacement({}, {}, "patch")  # type: ignore[arg-type]


@unittest.skipUnless(_BINDING_READY, "typed control-safety binding not implemented")
class ControlSafetyFixtureDiscriminationTests(unittest.TestCase):
    """Prove the behavioral fixture rejects a fail-open implementation."""

    def test_fixture_rejects_fail_open_content_gate_for_the_right_reason(self) -> None:
        from harness_sdk.conformance.noncompliant_control_safety import (
            NonCompliantControlSafetyAdapter,
        )

        class _Check(ControlSafetyConformance, unittest.TestCase):
            def make_provider(self):
                return NonCompliantControlSafetyAdapter()

        result = run_conformance_case(_Check)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        failed_test, failure_text = result.failures[0]
        self.assertTrue(
            failed_test.id().endswith(
                "test_content_gate_blocks_without_disclosing_internal_reason"
            )
        )
        self.assertIn(
            "unsafe input crossed the content boundary",
            failure_text,
        )


    def test_fixture_rejects_a_malformed_failure_declaration(self) -> None:
        class _MalformedDeclaration(_CompliantControlSafety):
            failure_policy = "fail_open"

        class _Check(ControlSafetyConformance, unittest.TestCase):
            def make_provider(self):
                return _MalformedDeclaration()

        result = run_conformance_case(_Check)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        failed_test, failure_text = result.failures[0]
        self.assertTrue(failed_test.id().endswith("test_declared_failure_policy_is_well_formed"))
        self.assertIn("malformed failure_policy", failure_text)


if __name__ == "__main__":
    unittest.main()
