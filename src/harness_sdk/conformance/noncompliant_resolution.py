"""Deliberately non-compliant resolvers, for proving the fixture discriminates.

Convention 4 of ``README.md``. Each subclasses the compliant ``ReferenceResolver`` and
overrides **exactly one** behaviour, following the pattern
``NonCompliantExecutionEnvironmentAdapter(InMemoryExecutionEnvironmentAdapter)`` and
``NonCompliantToolEcosystemAdapter(_CompliantToolEcosystem)`` already use here.

Surgical stubs matter. A stub that fails every obligation cannot distinguish "the fixture
catches *this* violation" from "the fixture catches any broken resolver" — which is the
reason each adapter changes only one behavior.

Two adapters model plausible policies that are invalid for per-request resolution:
falling through when a named route is unknown and disabling all unselected competitors.

The last three are provider caches rather than resolvers. They exist because resolution
stops at the descriptor (R9) and the host caches what it builds, so the host holds the
only lever that can defeat tenant isolation after resolution has succeeded.

The import of ``ReferenceResolver`` from the test module is deliberate and matches
``noncompliant_tool_ecosystem``; the cycle is broken by the test module importing this one
lazily, inside its discrimination methods.
"""

from __future__ import annotations

from harness_sdk.common.resolution import (
    DeclinedCandidate,
    PluginDescriptor,
    Precedence,
    Resolution,
    ResolutionError,
    ResolutionFailure,
    ResolutionRequest,
    RouteRule,
)
from harness_sdk.conformance.test_resolution import (
    ReferenceProviderCache,
    ReferenceResolver,
)


class GuessesWhenAmbiguous(ReferenceResolver):
    """VIOLATES ambiguity handling by guessing instead of raising ``AMBIGUOUS``.

    The most consequential failure in the set. With two harnesses registered and no
    route, a guess silently sends work to whichever plugin registered first, and nothing
    downstream records that a choice was ever made.

    Overrides only the ambiguous branch: every other rung is inherited intact.
    """

    def resolve(self, request: ResolutionRequest) -> Resolution:
        try:
            return super().resolve(request)
        except ResolutionError as error:
            if error.failure is not ResolutionFailure.AMBIGUOUS:
                raise
            usable, declined = self._partition(
                self.candidates(request.dimension), request
            )
            return Resolution(
                request=request,
                chosen=usable[0],
                precedence=Precedence.SOLE_CANDIDATE,
                considered=declined,
            )


class IgnoresScopedRoute(ReferenceResolver):
    """VIOLATES route precedence: the default always beats a scoped route.

    Defeats scope-aware resolution entirely: a tenant configured onto harness B is served
    by the deployment default instead. The returned ``Resolution`` honestly reports
    ``DEFAULT_ROUTE``, so nothing but a behavioural check catches it.
    """

    def _route_for(
        self, request: ResolutionRequest, *, scoped: bool
    ) -> RouteRule | None:
        if scoped:
            return None
        return super()._route_for(request, scoped=False)


class FallsThroughOnUnknownRoute(ReferenceResolver):
    """VIOLATES unknown-route handling by falling through to inference.

    When multiple harnesses can serve a dimension, quietly selecting a different one
    from the configured route hides the substitution from downstream callers.
    """

    def resolve(self, request: ResolutionRequest) -> Resolution:
        try:
            return super().resolve(request)
        except ResolutionError as error:
            if error.failure is not ResolutionFailure.ROUTE_UNKNOWN:
                raise
            usable, declined = self._partition(
                self.candidates(request.dimension), request
            )
            return Resolution(
                request=request,
                chosen=usable[0],
                precedence=Precedence.SOLE_CANDIDATE,
                considered=declined,
            )


class IgnoresRequiredOperations(ReferenceResolver):
    """VIOLATES operation matching by ignoring ``required_operations``.

    ``Resolution.__post_init__`` refuses to construct the invalid outcome, so this stub
    raises ``ValueError`` rather than returning a bad ``Resolution``. That is itself the
    violation: the obligation is to *decline* the candidate and classify the failure, not
    to fail at construction — a caller cannot tell a contract breach from a bug.
    """

    def _partition(
        self, pool: tuple[PluginDescriptor, ...], request: ResolutionRequest
    ) -> tuple[tuple[PluginDescriptor, ...], tuple[DeclinedCandidate, ...]]:
        # Delegate with the operation requirement stripped, so the version check and its
        # decline records stay intact. An earlier draft returned an empty declined tuple
        # and thereby broke version classification as a side effect — which made the stub
        # fail two obligations and proved less than one clean violation would have.
        without_operations = ResolutionRequest(
            dimension=request.dimension,
            identity=request.identity,
            required_operations=frozenset(),
            host_interface_version=request.host_interface_version,
            explicit_plugin_id=request.explicit_plugin_id,
        )
        return super()._partition(pool, without_operations)


class DisablesCompetitors(ReferenceResolver):
    """VIOLATES registry stability by making competitors unresolvable.

    Overrides only the aftermath: the binding it returns is correct.

    This stub fails **two** obligations, and that is the finding rather than a fixture
    flaw. It breaks ``registry_is_not_mutated_by_resolving`` directly, and then
    ``scoped_route_beats_default_route`` as a consequence — that obligation resolves twice
    against one resolver, and the second tenant can no longer reach the harness the first
    resolution pruned. One mutation therefore causes two visible harms.
    """

    def resolve(self, request: ResolutionRequest) -> Resolution:
        resolution = super().resolve(request)
        self._descriptors = tuple(
            d
            for d in self._descriptors
            if d.dimension is not request.dimension
            or d.plugin_id == resolution.chosen.plugin_id
        )
        return resolution


# ---------------------------------------------------------------------------
# Provider caches (the host half of R9)
# ---------------------------------------------------------------------------
#
# These are caches, not resolvers, so they subclass ``ReferenceProviderCache`` rather
# than ``ReferenceResolver``. Each overrides ``_key`` and nothing else, because the key
# is the entire subject: nobody writes a cache keyed by nothing, they write one keyed by
# what seemed to identify the provider.


class CachesAcrossTenants(ReferenceProviderCache):
    """VIOLATES tenant isolation by keying on the descriptor alone.

    The reasonable-looking mistake, and the one worth a fixture: the descriptor *does*
    fully determine which provider class to build, so ``(dimension, plugin_id)`` reads
    like a complete identity. It is complete for "what to build" and silently wrong for
    "who it was built for". Tenant B is then handed the object created for tenant A —
    its connection, its credentials, its warmed state — while every scope record
    downstream still says ``tenant_id="B"``.
    """

    def _key(self, resolution: Resolution) -> object:
        return (resolution.chosen.dimension, resolution.chosen.plugin_id)


class CachesAcrossDimensions(ReferenceProviderCache):
    """VIOLATES per-dimension separation by trusting ``plugin_id`` to be unique.

    It is not: one plugin implementing N dimensions maps to N descriptors (R3) and may
    carry the same id on each. This cache is tenant-safe and still collides one plugin's
    memory provider with its own telemetry provider.
    """

    def _key(self, resolution: Resolution) -> object:
        return (resolution.request.identity.tenant_id, resolution.chosen.plugin_id)


class NeverCaches(ReferenceProviderCache):
    """VIOLATES nothing about isolation, and is why the reuse obligation exists.

    Building a fresh provider per call passes every separation test trivially. Without
    the reuse obligation the fixture would bless it, and a fixture that blesses "no
    cache at all" is not testing a cache.

    A key that is never equal to itself is a cache that never hits, expressed through
    the same one hook the other two use.
    """

    def _key(self, resolution: Resolution) -> object:
        return object()


__all__ = [
    "CachesAcrossDimensions",
    "CachesAcrossTenants",
    "DisablesCompetitors",
    "FallsThroughOnUnknownRoute",
    "GuessesWhenAmbiguous",
    "IgnoresRequiredOperations",
    "IgnoresScopedRoute",
    "NeverCaches",
]
