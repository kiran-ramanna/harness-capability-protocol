"""Reference model-selection provider: a declared candidate chain with fallback.

:class:`DeclaredChainModelSelection` implements ``ModelSelectionProvider``,
``ModelFallbackProvider`` and ``ModelReasoningProvider`` from data: a model catalog, the
configured primary and fallbacks, per-model entitlement requirements, and the routes a
selected model is invoked through.

* Selection walks the chain in order: the request's own selector first, then the
  configured primary, then the fallbacks, each selector once. The first resolved model
  that is eligible, available and not excluded is chosen.
* An explicit request selector that does not resolve raises
  :class:`NoEligibleModelError` at once instead of falling through to a configured model,
  and an empty or exhausted chain raises :class:`NoEligibleModelError` or
  :class:`FallbackExhaustedError`. Nothing is substituted silently (``SPEC.md`` [M-2]).
* A fallback plan excludes every target already attempted and keeps the declared order
  (``SPEC.md`` [M-1]).
* A reported outcome changes availability for later calls: success makes a model
  available, a retryable failure with a retry time puts it in cooldown, and any other
  failure, including ``FailureCategory.TIMEOUT``, makes it unavailable (``SPEC.md``
  [M-3]). Cooldown does not lapse by the clock: the provider holds what it was last told,
  and a later success report is what clears it, so selection stays deterministic.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime

from harness_sdk.substitution.model_selection import (
    Availability,
    AvailabilityState,
    CatalogEntry,
    CatalogQuery,
    CatalogSnapshot,
    ConfiguredCandidate,
    ConfiguredCandidates,
    Eligibility,
    FallbackCandidate,
    FallbackExhaustedError,
    FallbackPlan,
    InvocationTarget,
    ModelDescriptor,
    ModelLifecycle,
    ModelReference,
    ModelResolution,
    ModelSelector,
    NoEligibleModelError,
    OutcomeReceipt,
    OutcomeRejectedError,
    ReasoningDecision,
    ReasoningEffort,
    ReasoningRequest,
    ReasoningSource,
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


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _default_target(descriptor: ModelDescriptor) -> InvocationTarget:
    return InvocationTarget(
        provider_route=f"route-{descriptor.reference.provider}",
        model_route=f"target-{descriptor.reference.model}",
    )


def _candidate(value: ConfiguredCandidate | str, origin: SelectionOrigin) -> ConfiguredCandidate:
    if isinstance(value, ConfiguredCandidate):
        return value
    return ConfiguredCandidate(selector=ModelSelector(value=value), origin=origin)


class DeclaredChainModelSelection:
    """Data-driven reference provider for selection, fallback and reasoning.

    ``entitlements`` maps a model to the entitlements a caller must hold to use it.
    ``unobserved`` lists models whose availability starts ``UNKNOWN``; every other model
    starts ``AVAILABLE``. ``observed_at``, when given, is the fixed observation time of
    the catalog; otherwise ``clock`` is read on each call.
    """

    def __init__(
        self,
        descriptors: Iterable[ModelDescriptor],
        *,
        primary: ConfiguredCandidate | str | None,
        fallbacks: Sequence[ConfiguredCandidate | str] = (),
        config_revision: str,
        catalog_revision: str,
        origin: SelectionOrigin = SelectionOrigin.GLOBAL,
        entitlements: Mapping[ModelReference, Iterable[str]] | None = None,
        unobserved: Iterable[ModelReference] = (),
        observed_at: datetime | None = None,
        clock: Callable[[], datetime] = _utc_now,
        target: Callable[[ModelDescriptor], InvocationTarget] = _default_target,
    ) -> None:
        self._descriptors: tuple[ModelDescriptor, ...] = tuple(descriptors)
        references = [descriptor.reference for descriptor in self._descriptors]
        if len(set(references)) != len(references):
            raise ValueError("each model may be described once")
        self._primary = None if primary is None else _candidate(primary, origin)
        self._fallbacks = tuple(_candidate(item, origin) for item in fallbacks)
        self._config_revision = config_revision
        self._catalog_revision = catalog_revision
        self._entitlements = {
            reference: frozenset(required) for reference, required in (entitlements or {}).items()
        }
        self._observed_at = observed_at
        self._clock = clock
        self._target = target
        unknown = frozenset(unobserved)
        start = self._now()
        self._availability: dict[ModelReference, Availability] = {
            reference: (
                Availability(state=AvailabilityState.UNKNOWN, observed_at=None)
                if reference in unknown
                else Availability(state=AvailabilityState.AVAILABLE, observed_at=start)
            )
            for reference in references
        }

    def _now(self) -> datetime:
        return self._observed_at if self._observed_at is not None else self._clock()

    def availability(self, reference: ModelReference) -> Availability:
        """The availability currently held for ``reference``."""
        return self._availability[reference]

    # -- core --------------------------------------------------------------------------

    def configured_candidates(self, scope: SelectionScope) -> ConfiguredCandidates:
        """The declared primary and fallbacks, under the configuration revision."""
        return ConfiguredCandidates(
            revision=self._config_revision,
            scope=scope,
            primary=self._primary,
            fallbacks=self._fallbacks,
        )

    def _matches(self, selector: ModelSelector) -> tuple[ModelDescriptor, ...]:
        return tuple(
            descriptor
            for descriptor in self._descriptors
            if (
                selector.provider_hint is None
                or selector.provider_hint == descriptor.reference.provider
            )
            and (
                selector.value == descriptor.reference.model or selector.value in descriptor.aliases
            )
        )

    def resolve_model(self, selector: ModelSelector, scope: SelectionScope) -> ModelResolution:
        """Resolve a selector by model name or alias; never guesses between several."""
        del scope
        matches = self._matches(selector)
        if not matches:
            return ModelResolution(selector=selector, status=ResolutionStatus.UNKNOWN)
        if len(matches) > 1:
            return ModelResolution(
                selector=selector,
                status=ResolutionStatus.AMBIGUOUS,
                alternatives=tuple(item.reference for item in matches),
            )
        descriptor = matches[0]
        return ModelResolution(
            selector=selector,
            status=ResolutionStatus.RESOLVED,
            descriptor=descriptor,
            matched_alias=selector.value if selector.value in descriptor.aliases else None,
        )

    def _evaluate(self, descriptor: ModelDescriptor, query: CatalogQuery) -> CatalogEntry:
        requirements = query.requirements
        capabilities = descriptor.capabilities
        reasons: list[RejectionReason] = []

        def reject(reason: RejectionReason) -> None:
            if reason not in reasons:
                reasons.append(reason)

        required_entitlements = self._entitlements.get(descriptor.reference, frozenset())
        entitled = required_entitlements <= query.access.entitlements
        if not entitled:
            reject(RejectionReason.NOT_ENTITLED)

        met = True
        for required_modalities, supported_modalities in (
            (requirements.input_modalities, capabilities.input_modalities),
            (requirements.output_modalities, capabilities.output_modalities),
        ):
            if not required_modalities <= supported_modalities:
                met = False
                reject(RejectionReason.CAPABILITY_UNSUPPORTED)
        for required, support in (
            (requirements.requires_tools, capabilities.tools),
            (requirements.requires_structured_output, capabilities.structured_output),
            (requirements.requires_reasoning, capabilities.reasoning.support),
        ):
            if not required:
                continue
            if support is SupportLevel.UNKNOWN:
                met = False
                reject(RejectionReason.CAPABILITY_UNKNOWN)
            elif support is SupportLevel.UNSUPPORTED:
                met = False
                reject(RejectionReason.CAPABILITY_UNSUPPORTED)
        for minimum, limit, unknown, too_low in (
            (
                requirements.minimum_context_tokens,
                descriptor.limits.context_tokens,
                RejectionReason.CONTEXT_LIMIT_UNKNOWN,
                RejectionReason.CONTEXT_LIMIT_TOO_LOW,
            ),
            (
                requirements.minimum_output_tokens,
                descriptor.limits.max_output_tokens,
                RejectionReason.OUTPUT_LIMIT_UNKNOWN,
                RejectionReason.OUTPUT_LIMIT_TOO_LOW,
            ),
        ):
            if minimum is None:
                continue
            if limit is None:
                met = False
                reject(unknown)
            elif limit < minimum:
                met = False
                reject(too_low)
        ceiling = requirements.price_ceiling
        if ceiling is not None:
            pricing = descriptor.pricing
            if pricing.currency != ceiling.currency:
                met = False
                reject(RejectionReason.PRICE_UNKNOWN)
            for maximum, actual in (
                (ceiling.input_per_million, pricing.input_per_million),
                (ceiling.output_per_million, pricing.output_per_million),
            ):
                if maximum is None:
                    continue
                if actual is None:
                    met = False
                    reject(RejectionReason.PRICE_UNKNOWN)
                elif actual > maximum:
                    met = False
                    reject(RejectionReason.PRICE_EXCEEDS_LIMIT)
        availability = self._availability[descriptor.reference]
        if (
            requirements.require_observed_available
            and availability.state is AvailabilityState.UNKNOWN
        ):
            met = False
            reject(RejectionReason.AVAILABILITY_UNOBSERVED)
        lifecycle = descriptor.lifecycle
        lifecycle_allowed = lifecycle is not ModelLifecycle.RETIRED and (
            lifecycle is not ModelLifecycle.DEPRECATED or requirements.allow_deprecated
        )
        if lifecycle is ModelLifecycle.RETIRED:
            reject(RejectionReason.RETIRED)
        elif lifecycle is ModelLifecycle.DEPRECATED and not requirements.allow_deprecated:
            reject(RejectionReason.DEPRECATED)
        return CatalogEntry(
            descriptor=descriptor,
            eligibility=Eligibility(
                allowlisted=True,
                entitled=entitled,
                requirements_met=met,
                lifecycle_allowed=lifecycle_allowed,
                reasons=tuple(reasons),
            ),
            availability=availability,
        )

    def catalog(self, query: CatalogQuery) -> CatalogSnapshot:
        """Every described model, evaluated against the query."""
        return CatalogSnapshot(
            revision=self._catalog_revision,
            observed_at=self._now(),
            query=query,
            entries=tuple(self._evaluate(descriptor, query) for descriptor in self._descriptors),
        )

    def _chain(
        self, request: SelectionRequest
    ) -> tuple[tuple[ModelSelector, SelectionOrigin], ...]:
        chain: list[tuple[ModelSelector, SelectionOrigin]] = []
        if request.requested is not None:
            chain.append((request.requested, SelectionOrigin.REQUEST))
        if self._primary is not None:
            chain.append((self._primary.selector, self._primary.origin))
        chain.extend((item.selector, item.origin) for item in self._fallbacks)
        seen: set[tuple[str | None, str]] = set()
        ordered: list[tuple[ModelSelector, SelectionOrigin]] = []
        for selector, origin in chain:
            key = (selector.provider_hint, selector.value)
            if key not in seen:
                seen.add(key)
                ordered.append((selector, origin))
        return tuple(ordered)

    def _snapshot(self, request: SelectionRequest) -> CatalogSnapshot:
        return self.catalog(
            CatalogQuery(
                scope=request.scope, access=request.access, requirements=request.requirements
            )
        )

    def select_model(self, request: SelectionRequest) -> SelectionDecision:
        """The first eligible, available, non-excluded model in the declared chain."""
        snapshot = self._snapshot(request)
        entries = {entry.descriptor.reference: entry for entry in snapshot.entries}
        considered: list[CatalogEntry] = []
        for index, (selector, origin) in enumerate(self._chain(request)):
            resolution = self.resolve_model(selector, request.scope)
            if resolution.status is not ResolutionStatus.RESOLVED:
                if origin is SelectionOrigin.REQUEST:
                    raise NoEligibleModelError(tuple(considered))
                continue
            assert resolution.descriptor is not None
            entry = entries[resolution.descriptor.reference]
            considered.append(entry)
            if entry.descriptor.reference in request.excluded or not entry.selectable:
                continue
            return SelectionDecision(
                request=request,
                selected=SelectedModel(
                    descriptor=entry.descriptor, target=self._target(entry.descriptor)
                ),
                selector=selector,
                origin=origin,
                candidate_index=index,
                catalog_revision=snapshot.revision,
                decided_at=snapshot.observed_at,
                considered=tuple(considered),
            )
        raise NoEligibleModelError(tuple(considered))

    # -- fallback ----------------------------------------------------------------------

    def plan_fallback(
        self, request: SelectionRequest, attempts: tuple[SelectionAttempt, ...]
    ) -> FallbackPlan:
        """The remaining eligible chain, in declared order, without attempted targets."""
        attempted = {attempt.selected.descriptor.reference for attempt in attempts} | set(
            request.excluded
        )
        snapshot = self._snapshot(request)
        entries = {entry.descriptor.reference: entry for entry in snapshot.entries}
        planned: list[FallbackCandidate] = []
        seen: set[ModelReference] = set()
        for selector, origin in self._chain(request):
            resolution = self.resolve_model(selector, request.scope)
            if resolution.status is not ResolutionStatus.RESOLVED:
                continue
            assert resolution.descriptor is not None
            reference = resolution.descriptor.reference
            if reference in attempted or reference in seen:
                continue
            entry = entries[reference]
            if not entry.selectable:
                continue
            seen.add(reference)
            planned.append(
                FallbackCandidate(
                    selected=SelectedModel(
                        descriptor=entry.descriptor, target=self._target(entry.descriptor)
                    ),
                    selector=selector,
                    origin=origin,
                    rank=len(planned),
                )
            )
        if not planned:
            raise FallbackExhaustedError(tuple(attempted))
        return FallbackPlan(
            request=request,
            catalog_revision=snapshot.revision,
            generated_at=snapshot.observed_at,
            candidates=tuple(planned),
        )

    def report_outcome(self, attempt: SelectionAttempt) -> OutcomeReceipt:
        """Record an attempt's outcome so it shapes later selection."""
        reference = attempt.selected.descriptor.reference
        if reference not in self._availability:
            raise OutcomeRejectedError("unknown selected model")
        outcome = attempt.outcome
        if outcome.succeeded:
            availability = Availability(
                state=AvailabilityState.AVAILABLE, observed_at=attempt.occurred_at
            )
        elif outcome.retryable and outcome.retry_at is not None:
            availability = Availability(
                state=AvailabilityState.COOLDOWN,
                observed_at=attempt.occurred_at,
                retry_at=outcome.retry_at,
                reason=outcome.category,
                detail=outcome.detail,
            )
        else:
            availability = Availability(
                state=AvailabilityState.UNAVAILABLE,
                observed_at=attempt.occurred_at,
                reason=outcome.category,
                detail=outcome.detail,
            )
        self._availability[reference] = availability
        return OutcomeReceipt(
            reference=reference, availability=availability, recorded_at=attempt.occurred_at
        )

    # -- reasoning ---------------------------------------------------------------------

    def resolve_reasoning(
        self, selection: SelectionDecision, request: ReasoningRequest
    ) -> ReasoningDecision:
        """Request effort, else scope default, else the model's default; refuse unsupported."""
        reference = selection.selected.descriptor.reference
        profile = selection.selected.descriptor.capabilities.reasoning
        disabled = ReasoningDecision(
            reference=reference,
            enabled=False,
            effort=None,
            transport_value=None,
            source=ReasoningSource.DISABLED,
        )
        effort: ReasoningEffort
        if request.requested_effort is not None:
            effort, source = request.requested_effort, ReasoningSource.REQUEST
        elif request.scope_default is not None:
            effort, source = request.scope_default, ReasoningSource.SCOPE_DEFAULT
        elif profile.default_effort is not None:
            effort, source = profile.default_effort, ReasoningSource.MODEL_DEFAULT
        else:
            if request.required:
                raise UnsupportedReasoningError(reference, None)
            return disabled
        if effort is ReasoningEffort.OFF:
            return disabled
        if profile.support is not SupportLevel.SUPPORTED or effort not in profile.supported_efforts:
            raise UnsupportedReasoningError(reference, effort)
        labels = {item.effort: item.value for item in profile.transport_labels}
        return ReasoningDecision(
            reference=reference,
            enabled=True,
            effort=effort,
            transport_value=labels.get(effort, effort.value),
            source=source,
        )


__all__ = ["DeclaredChainModelSelection"]
