"""Protocol surface for the control-safety capability.

See the package docstring (``harness_sdk.substitution.control_safety``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.substitution.control_safety.models import (
    ActionAuthorization,
    ActionAuthorizationRequest,
    AdmissionDecision,
    AdmissionFinalizationRequest,
    AdmissionReceipt,
    AdmissionRequest,
    CancellationReceipt,
    CancellationRequest,
    ContentDecision,
    ContentEvaluationRequest,
    RunDecision,
    RunEvaluationRequest,
    SanitizationRequest,
    SanitizationResult,
)


@runtime_checkable
class ControlSafetyProvider(Protocol):
    """Core control-safety contract: permission for content crossing a boundary.

    Content permission is the irreducible safety function. A control-safety implementation
    that cannot say whether content may cross a boundary is not providing safety at all,
    whatever else it offers.

    Action authorization, resource admission, aggregate run control and sanitization are
    four separable policies, each declared as its own extension below. A harness
    provides the core and whichever of the four it has.
    """

    async def evaluate_content(
        self,
        request: ContentEvaluationRequest,
    ) -> ContentDecision:
        """Evaluate content before it crosses its declared boundary.

        ``BLOCK`` is terminal. ``REPLACE`` returns a fresh normalized artifact.
        Provider failure at a mandatory safety boundary must not be converted
        to ``ALLOW`` by the adapter. A provider declares how its errors and timeouts
        are resolved with a ``failure_policy`` attribute; with none declared, both are
        fail-closed. ``content_decision_on_failure`` gives the recorded decision.

        The provider returns the final typed decision for this boundary.
        Adapters may not reinterpret findings to weaken that decision.
        """
        ...

@runtime_checkable
class ControlActionsProvider(ControlSafetyProvider, Protocol):
    """Extension ``actions``: authorize one non-tool action before its side effects.

    A separable policy. A harness may gate content without ever presenting a general
    action for authorization. Implementations advertise this extension only when they
    can evaluate stable action identity, effects, targets, and risk hints.
    """

    async def authorize_action(
        self,
        request: ActionAuthorizationRequest,
    ) -> ActionAuthorization:
        """Authorize one non-tool action before side effects begin.

        ``ActionKind.TOOL_CALL`` is outside this operation and must raise
        ``ToolCallPolicyOwnershipError``. Tool-call allow/deny/approval belongs
        to ``ToolEcosystemProvider.authorize_tool_call``.

        Authorization receives policy context but does not execute the action
        or present approval UI.
        """
        ...

@runtime_checkable
class ControlAdmissionProvider(ControlSafetyProvider, Protocol):
    """Extension ``admission``: reserve resource quantities before work begins.

    The two operations are paired deliberately, because a grant that is never finalized
    leaks quota. An implementation claiming only one of them is treated as not providing
    the extension at all rather than as providing half of it.
    """

    async def admit(
        self,
        request: AdmissionRequest,
    ) -> AdmissionDecision:
        """Admit, reject, or delay work before its resources are consumed.

        Only ``ADMIT`` returns a grant. A caller must not start work on
        ``REJECT`` or ``DELAY``.

        Admission represents hard resource policy before work begins, not a
        retry response after a limit has already been exceeded.
        """
        ...

    async def finalize_admission(
        self,
        request: AdmissionFinalizationRequest,
    ) -> AdmissionReceipt:
        """Settle consumed and released resources for one admission grant.

        Finalization is terminal and must be idempotent for one
        ``finalization_id``.

        Every admitted grant reaches one terminal settlement that accounts for
        consumed and released quantities.
        """
        ...

@runtime_checkable
class ControlRunProvider(ControlSafetyProvider, Protocol):
    """Extension ``run_control``: govern and stop one aggregate run.

    A separable policy, and paired for the same reason admission is: evaluating that a run
    must stop without being able to cancel it is a metric rather than a control.
    """

    async def evaluate_run(
        self,
        request: RunEvaluationRequest,
    ) -> RunDecision:
        """Evaluate aggregate continuation state for one active run.

        Tool-call-specific repetition remains outside this operation. A
        ``STOP`` decision is terminal for further model/action iterations.

        The provider evaluates aggregate counters only; it neither inspects nor
        authorizes individual tool calls.
        """
        ...

    async def cancel_run(
        self,
        request: CancellationRequest,
    ) -> CancellationReceipt:
        """Cancel named run targets and return an idempotent receipt.

        Unknown or already-terminal work is a typed outcome, not an exception
        invented by the adapter.

        The provider propagates cancellation to every named in-flight action
        and child run that the host reports as supported.
        """
        ...

@runtime_checkable
class ControlSanitizationProvider(ControlSafetyProvider, Protocol):
    """Extension ``sanitization``: mask sensitive text for a declared destination.

    A separable policy, and the one most clearly not an authorization: it transforms text
    rather than deciding anything, so a harness may sanitize without any of the other three
    extensions, or gate content without ever sanitizing.
    """

    async def sanitize(
        self,
        request: SanitizationRequest,
    ) -> SanitizationResult:
        """Sanitize text for a declared destination and report replacements.

        Sanitization does not itself authorize delivery, execution, or
        persistence.

        The policy is destination-aware and reports ordered replacement
        metadata. A fixed sink-specific scrubber does not satisfy this
        operation.
        """
        ...
