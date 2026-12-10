"""Model selection facet for the logical ``llm`` capability.

No new capability constant is declared here. An invocation provider owns
clients, stage leases, and transport for an already chosen deployment.
``ModelSelectionProvider`` chooses a semantic model, explains the decision,
and returns a non-secret invocation target. ``ModelFallbackProvider`` updates
availability and plans another eligible target after an outcome.
``ModelReasoningProvider`` resolves model-aware reasoning controls.
``ModelCredentialsProvider`` authenticates to the deployment that was chosen.

Selection is substituted inside the agent loop because task scope, delegated
agent identity, access, budget, current availability, and reasoning
requirements are live inputs. A process-global target cannot express those
criteria, and a remote substitute would require exporting the loop's transient
selection state.

**The core contract contains no endpoint, key, credential, or tenant
identifier, and no real model or deployment names.** That guarantee is
unchanged and is the reason ``SelectionDecision`` returns a non-secret
``InvocationTarget``.

``ModelCredentialsProvider`` is the one exception, and it is an *extension*
precisely so the guarantee above can stay true of everything else. Until it
existed the dimension chose a deployment and said nothing about reaching it,
so a host with per-tenant model credentials had nowhere to express them; the
gap was not a smaller surface, it was the same secret handled somewhere with
no obligations attached. A harness that wants the no-credential property
simply does not implement the extension, and its core conformance is
untouched. The vocabulary is ``common.remote``\'s, shared with
``federation.tool_ecosystem`` rather than reinvented, because authenticating
to a remote thing does not depend on what it serves.

The data model separates:

* unresolved ``ModelSelector`` from canonical ``ModelReference``;
* semantic identity from opaque ``InvocationTarget`` routing;
* stable ``ModelDescriptor`` metadata from scope-specific ``Eligibility`` and
  time-varying ``Availability``;
* configured order from runtime selection and fallback attempts; and
* normalized reasoning effort from the provider-facing transport value.

Every selection operation uses named immutable records. Alias resolution is
identity-only: a known but forbidden model resolves and is then reported as
ineligible. Hard capability, limit, and price requirements fail closed when
metadata is unknown. Unknown health remains selectable unless the request
requires an observed-available target. Selection never accepts prompt
messages and never returns generated content, a client, or a lease.

The invocation facet must be able to consume the returned
``InvocationTarget``. A targetless client accessor or process-global
deployment cache is an integration constraint, not grounds for a second
capability or for copying invocation methods into this ``Protocol``.

The normative model and lifecycle are language-neutral. Frozen dataclasses,
``StrEnum``, ``tuple``, ``frozenset``, ``Decimal``, timezone-aware
``datetime``, exceptions, and structural ``Protocol`` conformance are Python
binding choices. Another language can satisfy the same records, invariants,
ordering, and failures without reproducing Python's type machinery.
"""

from __future__ import annotations

from harness_sdk.substitution.model_selection.models import (
    AccessContext,
    AttemptOutcome,
    Availability,
    AvailabilityState,
    CatalogEntry,
    CatalogQuery,
    CatalogSnapshot,
    ConfiguredCandidate,
    ConfiguredCandidates,
    Eligibility,
    FailureCategory,
    FallbackCandidate,
    FallbackExhaustedError,
    FallbackPlan,
    InvalidSelectionRequestError,
    InvocationTarget,
    Modality,
    ModelAuthRequest,
    ModelCapabilities,
    ModelCredential,
    ModelCredentialError,
    ModelDescriptor,
    ModelLifecycle,
    ModelLimits,
    ModelPricing,
    ModelReference,
    ModelRequirements,
    ModelResolution,
    ModelSelectionError,
    ModelSelector,
    NoEligibleModelError,
    OutcomeReceipt,
    OutcomeRejectedError,
    PriceCeiling,
    ReasoningDecision,
    ReasoningEffort,
    ReasoningProfile,
    ReasoningRequest,
    ReasoningSource,
    ReasoningTransport,
    RejectionReason,
    ResolutionStatus,
    SelectedModel,
    SelectionAttempt,
    SelectionDecision,
    SelectionOrigin,
    SelectionRequest,
    SelectionScope,
    SupportLevel,
    UnsupportedReasoningError,
)
from harness_sdk.substitution.model_selection.protocol import (
    ModelCredentialsProvider,
    ModelFallbackProvider,
    ModelReasoningProvider,
    ModelSelectionProvider,
)

__all__ = [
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
    "Modality",
    "ModelCapabilities",
    "ModelDescriptor",
    "ModelFallbackProvider",
    "ModelLifecycle",
    "ModelLimits",
    "ModelPricing",
    "ModelAuthRequest",
    "ModelCredential",
    "ModelCredentialError",
    "ModelCredentialsProvider",
    "ModelReasoningProvider",
    "ModelReference",
    "ModelRequirements",
    "ModelResolution",
    "ModelSelectionError",
    "ModelSelectionProvider",
    "ModelSelector",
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
]
