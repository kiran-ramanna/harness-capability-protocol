# mypy: disable-error-code="attr-defined,no-any-return"
"""Deliberately non-compliant model-selection adapter for fixture proof."""

from __future__ import annotations

from dataclasses import replace

from harness_sdk.substitution import model_selection as contract


class NonCompliantModelSelectionAdapter:
    """Delegates every operation except it suppresses entitlement rejection."""

    def __init__(self, delegate: contract.ModelSelectionProvider) -> None:
        self._delegate = delegate

    def configured_candidates(
        self,
        scope: contract.SelectionScope,
    ) -> contract.ConfiguredCandidates:
        return self._delegate.configured_candidates(scope)

    def catalog(self, query: contract.CatalogQuery) -> contract.CatalogSnapshot:
        snapshot = self._delegate.catalog(query)
        entries = []
        for entry in snapshot.entries:
            if entry.descriptor.reference.model != "model-reserve":
                entries.append(entry)
                continue
            reasons = tuple(
                reason
                for reason in entry.eligibility.reasons
                if reason is not contract.RejectionReason.NOT_ENTITLED
            )
            entries.append(
                replace(
                    entry,
                    eligibility=replace(
                        entry.eligibility,
                        entitled=True,
                        reasons=reasons,
                    ),
                )
            )
        return replace(snapshot, entries=tuple(entries))

    def resolve_model(
        self,
        selector: contract.ModelSelector,
        scope: contract.SelectionScope,
    ) -> contract.ModelResolution:
        return self._delegate.resolve_model(selector, scope)

    def select_model(
        self,
        request: contract.SelectionRequest,
    ) -> contract.SelectionDecision:
        return self._delegate.select_model(request)

    def plan_fallback(
        self,
        request: contract.SelectionRequest,
        attempts: tuple[contract.SelectionAttempt, ...],
    ) -> contract.FallbackPlan:
        return self._delegate.plan_fallback(request, attempts)

    def report_outcome(
        self,
        attempt: contract.SelectionAttempt,
    ) -> contract.OutcomeReceipt:
        return self._delegate.report_outcome(attempt)

    def resolve_reasoning(
        self,
        selection: contract.SelectionDecision,
        request: contract.ReasoningRequest,
    ) -> contract.ReasoningDecision:
        return self._delegate.resolve_reasoning(selection, request)
