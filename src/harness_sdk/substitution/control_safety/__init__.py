"""Control and safety policy for content, actions, resources, runs, and output.

This capability owns content evaluation, non-tool action authorization,
request admission and finalization, aggregate run evaluation, targeted
cancellation, and destination-aware sanitization. These decisions consume
live request and run state inside the agent loop. Substitution therefore
occurs in process rather than across a remote boundary that would expose
policy-sensitive content and mutable execution state.

This module defines ``CAPABILITY_CONTROL_SAFETY = "control_safety"``. It
models seven operations from the nouns crossing the boundary:
content evaluation, non-tool action authorization, destination-aware text
sanitization, request admission, admission finalization, aggregate run
evaluation, and targeted cancellation. It intentionally excludes a separate
``request_approval`` operation. Invocation-bound tool-call policy and approval
are owned exclusively by
``harness_sdk/federation/tool_ecosystem.py:ToolEcosystemProvider``.
Passing ``ActionKind.TOOL_CALL`` to ``authorize_action`` must raise
``ToolCallPolicyOwnershipError`` so neither capability silently claims or
disclaims the same decision.

Normative contract
------------------

The language-neutral model is specified in this docstring and in ``SPEC.md``.
A ``ControlContext`` correlates
one request with the shared ``harness_sdk/common/identity.py:
ExecutionIdentity`` — required tenant plus optional principal and session — and
with its own optional run and channel identity. It contains identifiers, not
credentials or customer data.

Failure semantics are declared, not assumed. A provider may expose a
``failure_policy`` (``harness_sdk.common.failure.FailurePolicy``) naming how a
binding resolves its errors and timeouts; one that declares nothing is
fail-closed for both. ``content_decision_on_failure`` is the decision a binding
records for a failed evaluation, and it never yields ``ALLOW`` at a mandatory
boundary. Rewrites are full replacements; ``to_replacement`` normalises a
merge-style rewrite from a hook system into that form.

Content enters as either text or the shared
``harness_sdk/model/message.py:Message``. Foreign messages must cross the
host-owned normalization boundary owned by ``context_assembly`` before
provider invocation;
``harness_sdk/model/wire.py:to_wire`` is downstream serialization and is
not that boundary. Evaluation returns allow, block, or a typed replacement.
Internal reasons and public explanations are separate, and findings never
need to repeat the triggering content.

General actions carry stable identity, effect, target, and risk hints.
Authorization allows or denies them but does not present approval UI.
Tool calls are rejected at this seam and routed to
``ToolEcosystemProvider.authorize_tool_call``.

Sanitization is a transformation, not an authorization decision. It receives
one text artifact and destination and returns a same-identity artifact plus
ordered replacement metadata. The contract defines no secret patterns,
customer values, prompts, tenant identifiers, or normative replacement text.

Admission reserves named resource quantities against typed hard limits.
Admitted work receives a grant bound to the admission request. Completion,
failure, cancellation, or expiry finalizes that grant and reports consumed
and released quantities. A delayed admission carries a retry interval and a
structured limit breach; a rejected or delayed request never carries a grant.

Run evaluation receives aggregate observations and hard limits, not raw
tool-call arguments. It can continue, warn, or stop. Per-tool repeated-call
policy remains tool-ecosystem policy; aggregate iterations, elapsed time,
token/cost usage, consecutive failures, and no-progress cycles belong here.

Cancellation names a run and explicit targets. It reports target-level
outcomes and is idempotent: a repeated cancellation does not create another
side effect. Providers must propagate cancellation to the named in-flight
actions and child runs where the host supports those targets.

All request and result records are immutable at the contract boundary. Tuple
order is semantic. Identifiers are non-empty, resource amounts are
non-negative, request demands and limits are positive, replacement ranges do
not overlap, and terminal decisions reject contradictory payloads.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
``StrEnum`` classifications, and typed exceptions; ``protocol`` carries the
``@runtime_checkable`` Protocol definitions. This module re-exports both in
full, so every existing import path (``harness_sdk.substitution.control_safety.X``)
continues to resolve exactly as it did when this capability was one file.
``@dataclass(frozen=True)``, ``StrEnum``, tuples, exceptions, asynchronous
methods, and structural ``Protocol`` conformance are binding choices. Another
language may use equivalent records, tagged unions, futures, and typed
failures. Python's ``@runtime_checkable`` checks attribute presence only; the
conformance fixture verifies behavior, including fail-closed content,
tool-policy ownership, grant finalization, aggregate stop limits, sanitization,
and idempotent targeted cancellation.

The reused ``Message`` type is mutable even when held by a frozen record.
Providers must not mutate it or any request graph; a replacement is returned
as a new normalized artifact.
"""

from __future__ import annotations

from harness_sdk.common.failure import (
    FailureMode,
    FailurePolicy,
    ProviderFault,
    declared_failure_policy,
)
from harness_sdk.common.rewrite import RewriteMode, to_replacement
from harness_sdk.substitution.control_safety.models import (
    CAPABILITY_CONTROL_SAFETY,
    ActionAuthorization,
    ActionAuthorizationRequest,
    ActionDisposition,
    ActionEffect,
    ActionIntent,
    ActionKind,
    ActionRiskHints,
    ActionTarget,
    AdmissionDecision,
    AdmissionDisposition,
    AdmissionFinalizationRequest,
    AdmissionGrant,
    AdmissionOutcome,
    AdmissionReceipt,
    AdmissionRequest,
    CancellationDisposition,
    CancellationReason,
    CancellationReceipt,
    CancellationRequest,
    CancellationTarget,
    CancellationTargetResult,
    ContentArtifact,
    ContentBoundary,
    ContentDecision,
    ContentDisposition,
    ContentEvaluationRequest,
    ContentFinding,
    ControlContext,
    ControlSafetyError,
    ControlScopeKind,
    DataDestination,
    FindingSeverity,
    ResourceLimit,
    ResourceLimitBreach,
    ResourceQuantity,
    ResourceScope,
    ResourceUnit,
    RunDecision,
    RunDisposition,
    RunEvaluationRequest,
    RunLimit,
    RunLimitBreach,
    RunMetric,
    RunObservation,
    RunPhase,
    RunSnapshot,
    SanitizationReplacement,
    SanitizationRequest,
    SanitizationResult,
    TextArtifact,
    ToolCallPolicyOwnershipError,
    content_decision_on_failure,
)
from harness_sdk.substitution.control_safety.protocol import (
    ControlActionsProvider,
    ControlAdmissionProvider,
    ControlRunProvider,
    ControlSafetyProvider,
    ControlSanitizationProvider,
)

__all__ = [
    "CAPABILITY_CONTROL_SAFETY",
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
    "FailureMode",
    "FailurePolicy",
    "FindingSeverity",
    "ProviderFault",
    "ResourceLimit",
    "ResourceLimitBreach",
    "ResourceQuantity",
    "ResourceScope",
    "ResourceUnit",
    "RewriteMode",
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
    "content_decision_on_failure",
    "declared_failure_policy",
    "to_replacement",
]
