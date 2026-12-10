"""Protocol surface for the model-selection capability.

See the package docstring (``harness_sdk.substitution.model_selection``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.common.remote import RemoteAuthHeaders
from harness_sdk.substitution.model_selection.models import (
    CatalogQuery,
    CatalogSnapshot,
    ConfiguredCandidates,
    FallbackPlan,
    ModelAuthRequest,
    ModelCredential,
    ModelResolution,
    ModelSelector,
    OutcomeReceipt,
    ReasoningDecision,
    ReasoningRequest,
    SelectionAttempt,
    SelectionDecision,
    SelectionRequest,
    SelectionScope,
)


@runtime_checkable
class ModelSelectionProvider(Protocol):
    """Core selection contract for the existing logical ``llm`` capability.

    Choosing *is* the dimension. ``select_model`` returns a decision carrying the
    candidates it considered, so ``catalog`` is core rather than an extension — a decision
    that could not name what it evaluated would not be explainable, and the whole point of
    this facet is that the choice is inspectable. ``configured_candidates`` supplies the
    order the decision walks and ``resolve_model`` supplies the identity it walks it with;
    neither is optional to a caller that has to choose anything.

    Availability-aware fallback and model-aware reasoning are additions on top of
    choosing, each declared as its own extension below. A harness that chooses one
    model per turn and never retries across models is a viable implementation of this
    dimension; a harness that cannot choose is not.
    """

    def configured_candidates(
        self,
        scope: SelectionScope,
    ) -> ConfiguredCandidates:
        """Return the configured primary and ordered alternatives for a scope.

        The result makes inherited global/default choice explicit and reports
        the configuration revision and actual origin. It does not resolve
        aliases, apply access policy, or inspect runtime health.

        Configuration origin and revision are part of the result so callers
        can distinguish explicit scope choices from inherited defaults.
        """
        ...

    def catalog(self, query: CatalogQuery) -> CatalogSnapshot:
        """Return revisioned descriptors with eligibility and availability.

        Each known model appears once. Stable capabilities, limits, price, and
        lifecycle remain separate from query-specific access/requirements and
        time-varying health. Unknown fields remain unknown.

        Selection requires this catalog because capability, access, price,
        lifecycle, and health cannot be evaluated from an opaque invocation
        client.
        """
        ...

    def resolve_model(
        self,
        selector: ModelSelector,
        scope: SelectionScope,
    ) -> ModelResolution:
        """Resolve alias/reference identity without applying access policy.

        A known but disallowed model returns ``resolved``; policy is reported
        later through ``Eligibility``. Unknown and ambiguous selectors are
        explicit values rather than guessed provider/model strings.

        Identity resolution remains separate from access policy so a known
        denial stays explicit rather than appearing to be an unknown model.
        """
        ...

    def select_model(self, request: SelectionRequest) -> SelectionDecision:
        """Choose the first selectable candidate and explain the decision.

        Explicit request, configured order, exclusions, access, requirements,
        lifecycle, and current availability are evaluated without invoking a
        model. Failure raises ``NoEligibleModelError`` with ordered
        evaluations.

        The typed request keeps task, scope, access, capability, limit, price,
        and availability criteria explicit instead of inheriting one
        process-global target.
        """
        ...


@runtime_checkable
class ModelFallbackProvider(ModelSelectionProvider, Protocol):
    """Extension ``fallback``: choose again after an attempt against a target failed.

    Paired deliberately. Planning a chain without recording what happened leaves the plan
    blind to the health it claims to be aware of, and recording outcomes without a plan to
    consume them is a metric rather than a capability. A descriptor claiming only one of
    the two is treated as not providing the extension at all.
    """

    def plan_fallback(
        self,
        request: SelectionRequest,
        attempts: tuple[SelectionAttempt, ...],
    ) -> FallbackPlan:
        """Return remaining selectable targets in configured order.

        Attempted, excluded, ineligible, cooldown, and unavailable targets are
        omitted without reordering survivors. Exhaustion raises
        ``FallbackExhaustedError`` rather than returning an empty success.

        Transport retries against one target do not satisfy cross-model
        fallback. The plan exposes ordered alternatives and the exclusions
        applied to them.
        """
        ...

    def report_outcome(self, attempt: SelectionAttempt) -> OutcomeReceipt:
        """Update target availability from one sanitized invocation outcome.

        Success clears cooldown, retryable failures can establish cooldown,
        and non-retryable target failures can mark the target unavailable.
        This operation records state only; it never retries or invokes.

        Availability changes only through sanitized outcomes, keeping
        transport errors and provider-specific details out of catalog state.
        """
        ...


@runtime_checkable
class ModelReasoningProvider(ModelSelectionProvider, Protocol):
    """Extension ``reasoning``: resolve model-aware reasoning effort for a decision.

    Independent of fallback — a harness may hold model-specific thinking defaults without
    any cross-model retry chain, or retry across models without ever exposing a reasoning
    control. Reasoning remains an extension because selection is useful even when no
    reasoning control is exposed.
    """

    def resolve_reasoning(
        self,
        selection: SelectionDecision,
        request: ReasoningRequest,
    ) -> ReasoningDecision:
        """Resolve normalized effort against the selected model's profile.

        Precedence is explicit request, scope default, then model default.
        Unsupported explicit or required reasoning raises
        ``UnsupportedReasoningError`` instead of silently weakening it.

        Reasoning values are normalized here rather than passed through as
        free-form transport settings, which permits model-specific defaults
        and validation.
        """
        ...


@runtime_checkable
class ModelCredentialsProvider(ModelSelectionProvider, Protocol):
    """Authenticating to the deployment this dimension just chose.

    An extension, not core, and the choice is deliberate. A harness whose models are
    reached through one ambient key configured at the process edge implements selection
    completely without ever resolving a credential, and making this core would declare
    every such harness non-conforming for solving the problem elsewhere. What is *not*
    acceptable is the previous state: the dimension returned an
    :class:`~harness_sdk.substitution.model_selection.models.InvocationTarget` and the
    contract said nothing at all about reaching it, so a host with per-tenant model
    credentials had no place to express them and no obligations to meet if it invented
    one.

    The vocabulary is
    :mod:`harness_sdk.common.remote`'s, shared with ``federation.tool_ecosystem`` rather
    than reinvented here. Authenticating to a remote thing is the same problem whether
    the remote thing serves tools or tokens.
    """

    async def resolve_model_auth(self, request: ModelAuthRequest) -> ModelCredential:
        """Resolve initial or refresh credentials for the selected deployment.

        The returned credential MUST be for ``request.selected`` -- its
        ``target.endpoint_id`` equals that model's ``target.provider_route``. A provider
        that returns some other deployment's credential hands the caller a key that
        works, against the wrong account.

        A deployment needing no credential returns ``auth_type`` of
        :data:`~harness_sdk.common.remote.AUTH_NONE`, not an error and not an empty
        target.

        Raises :class:`~harness_sdk.substitution.model_selection.models.ModelCredentialError`
        when the deployment is reachable but its credential cannot be resolved. An
        interactive credential awaiting a human is *not* that case: it is a successful
        resolution reporting ``requires_login``.
        """
        ...

    def build_model_auth_headers(self, credential: ModelCredential) -> RemoteAuthHeaders:
        """Project a resolved credential into transport headers.

        Pure projection, mirroring ``tool_ecosystem.build_remote_auth_headers``: it
        selects no deployment, refreshes no credential and performs no I/O. Calling it
        twice with the same credential MUST give the same headers -- a projection that
        varies is doing something other than projecting.

        A credential that ``requires_login`` has nothing to project and yields no
        headers, rather than headers carrying an empty token that a server would reject
        with a message about the wrong thing.
        """
        ...
