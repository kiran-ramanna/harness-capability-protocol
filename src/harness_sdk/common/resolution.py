"""Which harness implementation serves a dimension for one unit of work.

The dimension contracts describe *what* a provider does. Resolution defines *which*
registered implementation serves a request, so complete contracts can be registered,
enumerated, bound and swapped across harnesses.

Resolution combines four obligations:

* A closed slot id space prevents configuration and code from drifting apart.
* Descriptors declare dimensions, interface versions and operations without loading
  provider code.
* Explicit, scoped and default routes precede sole-candidate inference.
* Classified outcomes explain both successful choices and declined candidates.

Decisions R1–R10 are labelled where they apply in this module.

REGISTRATION AND BINDING
------------------------
Registration is non-exclusive: competing implementations remain available. Binding is
exclusive: each request resolves to one descriptor. This supports multiple harnesses
serving one dimension without disabling alternatives (R1).

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
* **Activate anything.** ``resolve()`` returns a description of which implementation
  should serve, never a live provider. Instantiation, lifecycle and caching stay with the
  host (R9). Descriptors alone must be sufficient to test and explain resolution.

  One exception is now named rather than left implicit: because the host caches, the
  host holds the only lever that can defeat tenant isolation after resolution has
  succeeded. :class:`ProviderInstanceKey` states what that cache must be keyed by. It
  is a value derived from a resolution, not a lifecycle model — R9 stands.
* **Model plugin lifecycle.** Configure, start, stop, health. No evidence for its shape
  yet.
* **Model a config file.** A persistence format may project a set of routes; the contract
  models routes, not files.
* **Carry an environment-variable rung.** Environment is a deployment mechanism; a host
  may feed its selection into an override or a route.

VERIFICATION COVERAGE
---------------------
This module sits outside the three family folders, so it is not covered by a dimension
kit. Coverage is ``harness_sdk/conformance/test_resolution.py``, which also asserts
``SLOTS`` has not drifted from the dimension modules' own ``CAPABILITY_*`` constants.
The closed slot id space prevents this structurally, and the conformance check enforces it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, runtime_checkable

from harness_sdk.common.dimensions import (
    SLOTS,
    Dimension,
    capability_for,
    has_slot,
)
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.operations import (
    missing_core,
    satisfied_extensions,
    unknown_operations,
)


def _require_identifier(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


# ---------------------------------------------------------------------------
# The slot registry (R3) — re-exported from `dimensions.py`
# ---------------------------------------------------------------------------
#
# `Dimension` and `SLOTS` live in `dimensions.py` so that `operations.py` and this module
# can both depend on them without either depending on the other. They are re-exported
# here because `from harness_sdk.common.resolution import Dimension` is the import
# every caller already uses.


# ---------------------------------------------------------------------------
# Versioning (R5)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class InterfaceVersion:
    """The version of a *dimension contract*, distinct from a plugin-API version.

    A record rather than a string, so no range grammar has to be invented or parsed.
    Compatibility with a host's plugin API does not prove compatibility with a dimension
    contract. A plugin can pass the host gate while implementing an older
    ``MemoryManagementProvider``, so this version is tracked separately.
    """

    major: int
    minor: int = 0

    def __post_init__(self) -> None:
        for name in ("major", "minor"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"InterfaceVersion.{name} must be an int")
            if value < 0:
                raise ValueError(f"InterfaceVersion.{name} must be non-negative")

    def is_compatible_with(self, host: object) -> bool:
        """Whether an implementation at this version may serve ``host``'s contract.

        Equal major, because a major bump is a breaking change. Minor not greater,
        because a host cannot honour a contract addition it does not know about.

        Fails closed on anything it does not understand. An unrecognised version cannot
        be proven compatible, so it is treated as incompatible.
        """
        if not isinstance(host, InterfaceVersion):
            return False
        return self.major == host.major and self.minor <= host.minor

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}"


# ---------------------------------------------------------------------------
# Harness and plugin identity (R6)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HarnessReference:
    """Which harness an implementation came from.

    Promoted out of ``training_bridge``, where it existed only for episode provenance.
    With two harnesses serving one dimension, "which harness served this turn" is a
    routine operational question, so it is required on every descriptor and carried on
    every resolution.
    """

    name: str
    version: str

    def __post_init__(self) -> None:
        _require_identifier(self.name, "HarnessReference.name")
        _require_identifier(self.version, "HarnessReference.version")

    def __str__(self) -> str:
        return f"{self.name}@{self.version}"


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    """One harness's implementation of one dimension, as declared — not as loaded.

    Exactly one dimension per descriptor (R3). A plugin implementing multiple dimensions
    maps to N descriptors. This keeps registration and resolution granular instead of
    treating a capability tuple as one indivisible implementation.
    """

    plugin_id: str
    harness: HarnessReference
    dimension: Dimension
    interface_version: InterfaceVersion

    #: Operation names this implementation actually provides. Declaring support per
    #: operation is what lets a harness implement six of memory's seven operations and
    #: still be resolvable for requests limited to those six (R4).
    supported_operations: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        _require_identifier(self.plugin_id, "PluginDescriptor.plugin_id")
        if not isinstance(self.dimension, Dimension):
            raise ValueError(
                "PluginDescriptor.dimension must be a Dimension; the slot id space is "
                "closed so config and code cannot drift"
            )
        if not has_slot(self.dimension):
            raise ValueError(
                f"PluginDescriptor.dimension {self.dimension.value!r} has no capability "
                "slot by argument, so no plugin can implement it"
            )
        for operation in self.supported_operations:
            _require_identifier(operation, "PluginDescriptor.supported_operations entry")
        # `supported_operations` was a free set of strings when it landed, so a descriptor
        # could claim an operation the dimension does not have and nothing objected. The
        # operation registry is the authority; a typo is now a defect here rather than a
        # mystery at resolution.
        unknown = unknown_operations(self.dimension, self.supported_operations)
        if unknown:
            raise ValueError(
                f"PluginDescriptor claims operations {self.dimension.value} does not "
                "declare: " + ", ".join(sorted(unknown))
            )
        absent_core = missing_core(self.dimension, self.supported_operations)
        if absent_core:
            raise ValueError(
                "PluginDescriptor must support the whole core of "
                f"{self.dimension.value}; missing " + ", ".join(sorted(absent_core))
            )

    @property
    def capability(self) -> str:
        """The capability value this descriptor claims. Never ``None``."""
        capability = capability_for(self.dimension)
        assert capability is not None  # guaranteed by __post_init__
        return capability

    @property
    def extensions(self) -> frozenset[str]:
        """Extensions this implementation fully provides.

        Fully, not partially: an extension whose operations are paired is not usable
        half-implemented, so a partial claim counts as absent.
        """
        return satisfied_extensions(self.dimension, self.supported_operations)

    def supports(self, operations: frozenset[str]) -> bool:
        return operations <= self.supported_operations

    def missing(self, operations: frozenset[str]) -> frozenset[str]:
        return frozenset(operations) - self.supported_operations


# ---------------------------------------------------------------------------
# Requests, routes and outcomes (R2, R7, R8)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RouteRule:
    """A configured choice: this dimension is served by this plugin.

    A persistence layer may project configured route or slot data into this record. The
    contract models routes, not files.

    ``tenant_id`` present makes the rule scoped; absent makes it the default for the
    dimension. Per-tenant routing lets one dimension select different implementations
    without making registration global-only.
    """

    dimension: Dimension
    plugin_id: str
    tenant_id: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.plugin_id, "RouteRule.plugin_id")
        if self.tenant_id is not None:
            _require_identifier(self.tenant_id, "RouteRule.tenant_id")
        if not isinstance(self.dimension, Dimension):
            raise ValueError("RouteRule.dimension must be a Dimension")

    @property
    def is_scoped(self) -> bool:
        return self.tenant_id is not None


@dataclass(frozen=True, slots=True)
class ResolutionRequest:
    """What is being asked for, and on whose behalf.

    Resolution depends only on ``(dimension, identity, config revision)`` (R2), so it is
    reproducible and explainable. A deployment-wide choice is the degenerate case where
    ``identity`` does not affect the outcome.
    """

    dimension: Dimension
    identity: ExecutionIdentity

    #: Operations the caller needs. A candidate lacking one is declined at resolution
    #: rather than failing when the call is made.
    required_operations: frozenset[str] = field(default_factory=frozenset)

    #: The host's dimension-contract version. Candidates are checked against it.
    host_interface_version: InterfaceVersion = field(
        default_factory=lambda: InterfaceVersion(1, 0)
    )

    #: Rung 1 — the caller names a plugin outright.
    explicit_plugin_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.dimension, Dimension):
            raise ValueError("ResolutionRequest.dimension must be a Dimension")
        if not isinstance(self.identity, ExecutionIdentity):
            raise ValueError(
                "ResolutionRequest.identity must be an ExecutionIdentity; a scoped "
                "route has nothing to key on otherwise"
            )
        if self.explicit_plugin_id is not None:
            _require_identifier(
                self.explicit_plugin_id, "ResolutionRequest.explicit_plugin_id"
            )
        for operation in self.required_operations:
            _require_identifier(
                operation, "ResolutionRequest.required_operations entry"
            )


class Precedence(StrEnum):
    """Which rung decided a resolution (R8).

    The resolver applies these rungs in order. Environment variables are a deployment
    mechanism, so a host may translate one into ``EXPLICIT`` or a route rather than
    adding another precedence rung.
    """

    EXPLICIT = "explicit"
    SCOPED_ROUTE = "scoped_route"
    DEFAULT_ROUTE = "default_route"
    SOLE_CANDIDATE = "sole_candidate"


class DeclineReason(StrEnum):
    """Why one candidate was not chosen. Every candidate considered carries one."""

    NOT_ROUTED = "not_routed"
    INCOMPATIBLE_INTERFACE = "incompatible_interface"
    OPERATION_UNSUPPORTED = "operation_unsupported"
    WRONG_DIMENSION = "wrong_dimension"


class ResolutionFailure(StrEnum):
    """Classified failure (R10).

    Classification identifies whether no implementation exists, a route is invalid,
    compatibility or operation checks failed, or selection was ambiguous. Callers can
    diagnose the responsible boundary without parsing an exception string.
    """

    NO_CANDIDATE = "no_candidate"
    AMBIGUOUS = "ambiguous"
    ROUTE_UNKNOWN = "route_unknown"
    INCOMPATIBLE_INTERFACE = "incompatible_interface"
    OPERATION_UNSUPPORTED = "operation_unsupported"
    NO_SLOT = "no_slot"


@dataclass(frozen=True, slots=True)
class DeclinedCandidate:
    """One candidate that was considered and not chosen, with the reason."""

    descriptor: PluginDescriptor
    reason: DeclineReason
    detail: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.reason, DeclineReason):
            raise ValueError("DeclinedCandidate.reason must be a DeclineReason")


@dataclass(frozen=True, slots=True)
class Resolution:
    """Which implementation should serve, and why it won (R7, R9).

    Carries no provider instance. Resolution explains a choice; the host instantiates.
    """

    request: ResolutionRequest
    chosen: PluginDescriptor
    precedence: Precedence
    considered: tuple[DeclinedCandidate, ...] = ()

    def __post_init__(self) -> None:
        if self.chosen.dimension is not self.request.dimension:
            raise ValueError(
                "Resolution.chosen serves a different dimension than was requested"
            )
        if not self.chosen.interface_version.is_compatible_with(
            self.request.host_interface_version
        ):
            raise ValueError(
                "Resolution.chosen is not compatible with the host interface version; "
                "an incompatible candidate must be declined, never chosen"
            )
        missing = self.chosen.missing(self.request.required_operations)
        if missing:
            raise ValueError(
                "Resolution.chosen is missing required operations: "
                + ", ".join(sorted(missing))
            )
        if any(
            declined.descriptor.plugin_id == self.chosen.plugin_id
            for declined in self.considered
        ):
            raise ValueError(
                "Resolution.chosen also appears among the declined candidates"
            )

    @property
    def harness(self) -> HarnessReference:
        """Which harness served this work. Always answerable (R6)."""
        return self.chosen.harness

    @property
    def instance_key(self) -> ProviderInstanceKey:
        """The identity any cached provider instance for this resolution must sit under.

        Still no instance and no instantiation — this is the *name* of a cache slot,
        not its contents, so R9 is intact.
        """
        return ProviderInstanceKey.for_resolution(self)


@dataclass(frozen=True, slots=True)
class ProviderInstanceKey:
    """What a host must key a cached provider instance by (R9).

    Resolution deliberately returns a descriptor and never an instance, so the host
    instantiates. Hosts cache that instantiation, because building a provider per call
    is not viable. **That cache is the one host action that can defeat tenant
    isolation**, and until this record existed the contract said nothing about it.

    The shape of the bug: ``ExecutionIdentity.tenant_id`` is required precisely because
    it is the isolation boundary, and every dimension's scope embeds it. A host that
    then caches by ``(dimension, plugin_id)`` hands tenant B the provider object built
    for tenant A — with A's connection, A's credentials, A's warmed state. Every scope
    record downstream still says ``tenant_id="B"`` and is still, in the only sense that
    matters, wrong. Nothing in the contract objected, because resolution had washed its
    hands at the descriptor and no dimension owns the host's cache.

    Membership, and why each member is here:

    ``tenant_id``
        The isolation boundary. The whole point.
    ``dimension``
        ``plugin_id`` is **not** unique on its own: a plugin implementing N dimensions
        maps to N descriptors (R3) and may reuse its id across them. Without this,
        one plugin's memory provider and its telemetry provider collide.
    ``plugin_id`` and ``interface_version``
        Together with ``dimension`` they identify which implementation would be built.
        Two registered versions of one plugin are two implementations, not one.

    Deliberately absent:

    ``principal_id``, ``agent_id``, ``subagent_id``
        Optional on ``ExecutionIdentity``, so keying on them would make cache identity
        depend on how much identity a host happens to populate — the same provider would
        be shared or not by accident of configuration. A provider needing per-principal
        separation has a stronger requirement than caching and should not be cached at all.
    ``session_id``, ``turn_id``
        Outliving a session is the reason to cache. Including them would define the
        cache to be useless, which is a way of not answering the question.

    ADAPTER OBLIGATION
        A host that caches provider instances keys the cache by this record and nothing
        narrower. Widening it is always safe — a host free to over-separate may add its
        own members — but no member here may be dropped. A host that does not cache has
        nothing to do.

    The fixture (``ProviderCacheConformance``) tests both halves, because either alone
    is trivially satisfiable: a cache that never reuses anything is perfectly isolated
    and perfectly pointless, and a cache that always reuses is efficient and unsafe.
    """

    tenant_id: str
    dimension: Dimension
    plugin_id: str
    interface_version: InterfaceVersion

    def __post_init__(self) -> None:
        _require_identifier(self.tenant_id, "ProviderInstanceKey.tenant_id")
        if not isinstance(self.dimension, Dimension):
            raise ValueError("ProviderInstanceKey.dimension must be a Dimension")
        _require_identifier(self.plugin_id, "ProviderInstanceKey.plugin_id")
        if not isinstance(self.interface_version, InterfaceVersion):
            raise ValueError(
                "ProviderInstanceKey.interface_version must be an InterfaceVersion"
            )

    @classmethod
    def for_resolution(cls, resolution: Resolution) -> ProviderInstanceKey:
        """Derive the key from a resolution, so a host never assembles one by hand.

        Every member comes from the resolution; there is no argument for a host to get
        wrong, which is the point of offering this rather than a prose rule.
        """
        if not isinstance(resolution, Resolution):
            raise ValueError("ProviderInstanceKey.for_resolution needs a Resolution")
        return cls(
            tenant_id=resolution.request.identity.tenant_id,
            dimension=resolution.chosen.dimension,
            plugin_id=resolution.chosen.plugin_id,
            interface_version=resolution.chosen.interface_version,
        )

    def __str__(self) -> str:
        return (
            f"{self.tenant_id}/{self.dimension.value}/"
            f"{self.plugin_id}@{self.interface_version}"
        )


class ResolutionError(RuntimeError):
    """No implementation could be bound, with the failure classified.

    ``RuntimeError`` matches the failure base used by six modules in this package. Three
    others use ``Exception``; that inconsistency is a known open item.
    """

    def __init__(
        self,
        failure: ResolutionFailure,
        message: str,
        *,
        dimension: Dimension | None = None,
        considered: tuple[DeclinedCandidate, ...] = (),
    ) -> None:
        self.failure = failure
        self.dimension = dimension
        self.considered = considered
        super().__init__(f"[{failure.value}] {message}")


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------


@runtime_checkable
class PluginResolver(Protocol):
    """Chooses which registered implementation serves a dimension for one request."""

    def resolve(self, request: ResolutionRequest) -> Resolution:
        """Return the implementation that should serve, or raise ``ResolutionError``.

        Obligations, all fixture-enforced:

        * The registry is non-exclusive; no candidate is disabled to make a binding
          exclusive (R1).
        * Precedence is explicit, then scoped route, then default route, then sole
          candidate (R8).
        * Two or more compatible candidates and no route is ``AMBIGUOUS``, never a guess.
        * A route naming an unregistered plugin is ``ROUTE_UNKNOWN``. Falling through
          would quietly serve a different harness than configured, so configured intent
          fails closed.
        * A candidate failing the version rule or missing a required operation is
          declined and reported, never chosen.
        * A dimension with no slot is ``NO_SLOT``.
        * Nothing is instantiated (R9). The host instantiates and caches, keying that
          cache by :class:`ProviderInstanceKey`.
        """
        ...

    def candidates(self, dimension: Dimension) -> tuple[PluginDescriptor, ...]:
        """Every descriptor registered for ``dimension``, in registration order.

        Reads descriptors only and executes no plugin code. Discovery must remain
        side-effect-free and safe before provider activation.
        """
        ...


__all__ = [
    "SLOTS",
    "DeclineReason",
    "DeclinedCandidate",
    "Dimension",
    "HarnessReference",
    "InterfaceVersion",
    "Precedence",
    "PluginDescriptor",
    "PluginResolver",
    "ProviderInstanceKey",
    "Resolution",
    "ResolutionError",
    "ResolutionFailure",
    "ResolutionRequest",
    "RouteRule",
    "capability_for",
    "has_slot",
]
