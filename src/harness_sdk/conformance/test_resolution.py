"""Conformance for the resolution contract.

Four parts:

1. **Structural** — the records reject invalid states.
2. **Drift** — ``SLOTS`` is asserted against the dimension modules' own ``CAPABILITY_*``
   constants. ``common/`` stays a leaf and imports no dimension module, so this test is
   what stops the slot registry drifting from the contracts it names.
3. **Behavioural** — ``ResolutionConformance`` states the eleven obligations. A reference
   resolver in this file satisfies them and doubles as the executable specification.
   ``ProviderCacheConformance`` covers the host's side of R9: resolution stops at the
   descriptor, so the host instantiates and caches, and that cache is the one host action
   that can defeat tenant isolation after resolution has already succeeded.
4. **Discrimination** — five deliberately non-compliant resolvers and three
   non-compliant caches are run and observed failing.
"""

from __future__ import annotations

import dataclasses
import unittest
from abc import abstractmethod
from collections.abc import Callable
from typing import Protocol, cast, runtime_checkable
from unittest import mock

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import (
    SLOTS,
    DeclinedCandidate,
    DeclineReason,
    Dimension,
    HarnessReference,
    InterfaceVersion,
    PluginDescriptor,
    PluginResolver,
    Precedence,
    ProviderInstanceKey,
    Resolution,
    ResolutionError,
    ResolutionFailure,
    ResolutionRequest,
    RouteRule,
    capability_for,
    has_slot,
)
from harness_sdk.conformance.base import _ConformanceMixinBase, run_conformance_case

HOST = InterfaceVersion(1, 2)
HARNESS_A = HarnessReference(name="harness-a", version="1.5")
HARNESS_B = HarnessReference(name="harness-b", version="0.4")

CONTEXT_OPS = frozenset(
    {
        "build_system_prompt",
        "build_dynamic_context",
        "build_input_messages",
        "assemble",
    }
)

MEMORY_OPS = frozenset(
    {
        "load_session",
        "save_session",
        "assess_compaction",
        "compact",
        "load_user_profile",
        "search_memory",
        "prune_sessions",
    }
)

DEFAULT_INTERFACE_VERSION = InterfaceVersion(1, 0)


def _descriptor(
    plugin_id: str,
    harness: HarnessReference,
    *,
    dimension: Dimension = Dimension.MEMORY_MANAGEMENT,
    version: InterfaceVersion = DEFAULT_INTERFACE_VERSION,
    operations: frozenset[str] = MEMORY_OPS,
) -> PluginDescriptor:
    return PluginDescriptor(
        plugin_id=plugin_id,
        harness=harness,
        dimension=dimension,
        interface_version=version,
        supported_operations=operations,
    )


def _identity(tenant: str = "instance-alpha") -> ExecutionIdentity:
    return ExecutionIdentity(tenant_id=tenant, session_id="conv-1", turn_id="conv-1:1")


def _request(
    *,
    tenant: str = "instance-alpha",
    operations: frozenset[str] = frozenset(),
    explicit: str | None = None,
    dimension: Dimension = Dimension.MEMORY_MANAGEMENT,
) -> ResolutionRequest:
    return ResolutionRequest(
        dimension=dimension,
        identity=_identity(tenant),
        required_operations=operations,
        host_interface_version=HOST,
        explicit_plugin_id=explicit,
    )


# ---------------------------------------------------------------------------
# 1. Structural
# ---------------------------------------------------------------------------


class SlotRegistryTests(unittest.TestCase):
    def test_every_dimension_is_named(self) -> None:
        """The fix for PROPOSED_CAPABILITIES listing six of nine.

        The count is asserted as well as the set equality, so adding a `Dimension`
        member without deciding its slot fails here rather than downstream.
        """
        self.assertEqual(len(SLOTS), 12)
        self.assertEqual(set(SLOTS), set(Dimension))

    def test_subagent_delegation_has_its_own_capability_value(self) -> None:
        """It extends neither `tools` nor `llm`: a harness may have both and still be
        unable to delegate, which is the gap the dimension closes."""
        self.assertEqual(
            capability_for(Dimension.SUBAGENT_DELEGATION), "subagent_delegation"
        )
        self.assertNotIn(
            capability_for(Dimension.SUBAGENT_DELEGATION),
            {SLOTS[Dimension.TOOL_ECOSYSTEM], SLOTS[Dimension.MODEL_SELECTION]},
        )

    def test_evaluation_reward_now_has_a_slot(self) -> None:
        """The dimension declares a capability constant and four Protocols."""
        self.assertEqual(capability_for(Dimension.EVALUATION_REWARD), "evaluation")
        self.assertTrue(has_slot(Dimension.EVALUATION_REWARD))

    def test_every_dimension_has_a_slot(self) -> None:
        for dimension in Dimension:
            with self.subTest(dimension=dimension.value):
                self.assertTrue(has_slot(dimension))

    def test_capability_values_are_unique(self) -> None:
        values = [v for v in SLOTS.values() if v is not None]
        self.assertEqual(len(values), len(set(values)))


class SlotDriftTests(unittest.TestCase):
    """SLOTS must not drift from the dimension modules' own capability constants."""

    def test_declared_capability_constants_match_slots(self) -> None:
        import importlib

        expected = {
            Dimension.CONTEXT_ASSEMBLY: (
                "harness_sdk.substitution.context_assembly",
                "CAPABILITY_CONTEXT_ASSEMBLY",
            ),
            Dimension.MEMORY_MANAGEMENT: (
                "harness_sdk.substitution.memory_management",
                "CAPABILITY_MEMORY",
            ),
            Dimension.EXECUTION_ENVIRONMENT: (
                "harness_sdk.substitution.execution_environment",
                "CAPABILITY_EXECUTION",
            ),
            Dimension.CONTROL_SAFETY: (
                "harness_sdk.substitution.control_safety",
                "CAPABILITY_CONTROL_SAFETY",
            ),
            Dimension.OBSERVABILITY: (
                "harness_sdk.substitution.observability",
                "CAPABILITY_OBSERVABILITY",
            ),
            Dimension.TRAINING_BRIDGE: (
                "harness_sdk.substitution.training_bridge",
                "CAPABILITY_TRAINING_BRIDGE",
            ),
            Dimension.PROTOCOL_ADAPTATION: (
                "harness_sdk.adaptation.protocol_adaptation",
                "CAPABILITY_ADAPTATION",
            ),
            Dimension.EVALUATION_REWARD: (
                "harness_sdk.substitution.evaluation_reward",
                "CAPABILITY_EVALUATION",
            ),
            Dimension.SUBAGENT_DELEGATION: (
                "harness_sdk.federation.subagent_delegation",
                "CAPABILITY_SUBAGENT_DELEGATION",
            ),
        }
        for dimension, (module_name, constant) in expected.items():
            with self.subTest(dimension=dimension.value):
                module = importlib.import_module(module_name)
                self.assertEqual(getattr(module, constant), SLOTS[dimension])

    def test_extended_dimensions_reuse_registered_capability_values(self) -> None:
        """tool_ecosystem and model_selection declare no constant of their own: they
        reuse the registered capability values."""
        self.assertEqual(SLOTS[Dimension.TOOL_ECOSYSTEM], "tools")
        self.assertEqual(SLOTS[Dimension.MODEL_SELECTION], "llm")


class InterfaceVersionTests(unittest.TestCase):
    def test_equal_version_is_compatible(self) -> None:
        self.assertTrue(InterfaceVersion(1, 2).is_compatible_with(HOST))

    def test_lower_minor_is_compatible(self) -> None:
        self.assertTrue(InterfaceVersion(1, 0).is_compatible_with(HOST))

    def test_higher_minor_is_not(self) -> None:
        """A host cannot honour a contract addition it does not know about."""
        self.assertFalse(InterfaceVersion(1, 3).is_compatible_with(HOST))

    def test_different_major_is_not(self) -> None:
        self.assertFalse(InterfaceVersion(2, 0).is_compatible_with(HOST))
        self.assertFalse(InterfaceVersion(0, 9).is_compatible_with(HOST))

    def test_fails_closed_on_a_foreign_value(self) -> None:
        """Foreign version representations are rejected rather than coerced."""
        self.assertFalse(InterfaceVersion(1, 0).is_compatible_with("1.0"))  # type: ignore[arg-type]

    def test_rejects_negative_and_non_integer(self) -> None:
        for major, minor in ((-1, 0), (1, -1), (1.0, 0), (True, 0)):
            with self.subTest(major=major, minor=minor):
                with self.assertRaises(ValueError):
                    InterfaceVersion(major, minor)  # type: ignore[arg-type]


class DescriptorTests(unittest.TestCase):
    def test_rejects_a_dimension_with_no_slot(self) -> None:
        with mock.patch.dict(SLOTS, {Dimension.OBSERVABILITY: None}):
            with self.assertRaises(ValueError):
                _descriptor("x", HARNESS_A, dimension=Dimension.OBSERVABILITY)

    def test_rejects_a_plain_string_dimension(self) -> None:
        with self.assertRaises(ValueError):
            PluginDescriptor(
                plugin_id="x",
                harness=HARNESS_A,
                dimension="memory_management",  # type: ignore[arg-type]
                interface_version=InterfaceVersion(1, 0),
            )

    def test_reports_missing_operations(self) -> None:
        partial = _descriptor(
            "p", HARNESS_A, operations=MEMORY_OPS - {"prune_sessions"}
        )
        self.assertFalse(partial.supports(MEMORY_OPS))
        self.assertEqual(partial.missing(MEMORY_OPS), frozenset({"prune_sessions"}))

    def test_partial_descriptor_declares_only_supported_operations(self) -> None:
        """A partial provider remains resolvable for the operations it declares."""
        partial_descriptor = _descriptor(
            "harness_a_memory",
            HARNESS_A,
            operations=MEMORY_OPS - {"prune_sessions"},
        )
        self.assertTrue(
            partial_descriptor.supports(MEMORY_OPS - {"prune_sessions"})
        )
        self.assertFalse(partial_descriptor.supports(MEMORY_OPS))

    def test_capability_is_never_none(self) -> None:
        self.assertEqual(_descriptor("p", HARNESS_A).capability, "memory")


class OperationRegistryTests(unittest.TestCase):
    """`supported_operations` is a checked claim, not a free set of strings."""

    def test_rejects_an_operation_the_dimension_does_not_have(self) -> None:
        with self.assertRaises(ValueError) as caught:
            _descriptor("typo", HARNESS_A, operations=MEMORY_OPS | {"compakt"})
        self.assertIn("does not", str(caught.exception))

    def test_rejects_a_descriptor_missing_part_of_the_core(self) -> None:
        with self.assertRaises(ValueError) as caught:
            _descriptor("no-core", HARNESS_A, operations=frozenset({"compact"}))
        self.assertIn("core", str(caught.exception))

    def test_core_only_descriptor_is_valid_and_claims_no_extensions(self) -> None:
        core_only = _descriptor(
            "core-only",
            HARNESS_A,
            operations=frozenset({"load_session", "save_session"}),
        )
        self.assertEqual(core_only.extensions, frozenset())

    def test_extensions_are_reported_when_fully_covered(self) -> None:
        d = _descriptor(
            "harness_a_memory",
            HARNESS_A,
            operations=MEMORY_OPS - {"prune_sessions"},
        )
        self.assertEqual(d.extensions, frozenset({"compaction", "recall"}))

    def test_a_half_implemented_extension_counts_as_absent(self) -> None:
        """Paired operations are not usable half-implemented, so a partial claim is not
        a claim at all."""
        d = _descriptor(
            "half",
            HARNESS_A,
            operations=frozenset({"load_session", "save_session", "assess_compaction"}),
        )
        self.assertNotIn("compaction", d.extensions)

    def test_every_slot_bearing_dimension_has_a_registered_core(self) -> None:
        from harness_sdk.common.dimensions import Dimension as Dim
        from harness_sdk.common.dimensions import has_slot
        from harness_sdk.common.operations import core_operations

        for dimension in Dim:
            if not has_slot(dimension):
                continue
            with self.subTest(dimension=dimension.value):
                self.assertTrue(core_operations(dimension))


class RequestAndResolutionTests(unittest.TestCase):
    def test_request_requires_a_real_identity(self) -> None:
        with self.assertRaises(ValueError):
            ResolutionRequest(
                dimension=Dimension.MEMORY_MANAGEMENT,
                identity="instance-alpha",  # type: ignore[arg-type]
            )

    def test_resolution_refuses_a_mismatched_dimension(self) -> None:
        """The descriptor is fully valid on its own; only the pairing is wrong.

        It carries context assembly's whole core deliberately — an under-declared
        descriptor would raise at construction and this test would then pass for the
        wrong reason.
        """
        other = _descriptor(
            "p",
            HARNESS_A,
            dimension=Dimension.CONTEXT_ASSEMBLY,
            operations=CONTEXT_OPS,
        )
        with self.assertRaises(ValueError):
            Resolution(
                request=_request(),
                chosen=other,
                precedence=Precedence.SOLE_CANDIDATE,
            )

    def test_resolution_refuses_an_incompatible_choice(self) -> None:
        with self.assertRaises(ValueError):
            Resolution(
                request=_request(),
                chosen=_descriptor("p", HARNESS_A, version=InterfaceVersion(2, 0)),
                precedence=Precedence.SOLE_CANDIDATE,
            )

    def test_resolution_refuses_a_choice_missing_an_operation(self) -> None:
        with self.assertRaises(ValueError):
            Resolution(
                request=_request(operations=MEMORY_OPS),
                chosen=_descriptor(
                    "p", HARNESS_A, operations=MEMORY_OPS - {"compact"}
                ),
                precedence=Precedence.SOLE_CANDIDATE,
            )

    def test_resolution_refuses_a_choice_also_listed_as_declined(self) -> None:
        chosen = _descriptor("p", HARNESS_A)
        with self.assertRaises(ValueError):
            Resolution(
                request=_request(),
                chosen=chosen,
                precedence=Precedence.SOLE_CANDIDATE,
                considered=(
                    DeclinedCandidate(chosen, DeclineReason.NOT_ROUTED),
                ),
            )

    def test_resolution_reports_the_harness(self) -> None:
        resolution = Resolution(
            request=_request(),
            chosen=_descriptor("harnessb_memory", HARNESS_B),
            precedence=Precedence.SOLE_CANDIDATE,
        )
        self.assertEqual(resolution.harness, HARNESS_B)
        self.assertEqual(str(resolution.harness), "harness-b@0.4")


class ProviderInstanceKeyTests(unittest.TestCase):
    """The key derives from a resolution and separates on every member it names."""

    def _resolution(
        self,
        *,
        tenant: str = "instance-alpha",
        plugin_id: str = "harness_a_memory",
        dimension: Dimension = Dimension.MEMORY_MANAGEMENT,
        version: InterfaceVersion = DEFAULT_INTERFACE_VERSION,
    ) -> Resolution:
        operations = (
            CONTEXT_OPS if dimension is Dimension.CONTEXT_ASSEMBLY else MEMORY_OPS
        )
        return Resolution(
            request=_request(tenant=tenant, dimension=dimension),
            chosen=_descriptor(
                plugin_id,
                HARNESS_A,
                dimension=dimension,
                version=version,
                operations=operations,
            ),
            precedence=Precedence.SOLE_CANDIDATE,
        )

    def test_key_is_derived_from_the_resolution(self) -> None:
        resolution = self._resolution()
        key = resolution.instance_key
        self.assertEqual(key.tenant_id, "instance-alpha")
        self.assertEqual(key.dimension, Dimension.MEMORY_MANAGEMENT)
        self.assertEqual(key.plugin_id, "harness_a_memory")
        self.assertEqual(key.interface_version, DEFAULT_INTERFACE_VERSION)
        self.assertEqual(key, ProviderInstanceKey.for_resolution(resolution))

    def test_deriving_the_key_activates_nothing(self) -> None:
        """R9 still holds: the key names a cache slot, it does not fill one.

        Falsifier is a new field on either record holding a provider. Both are compared
        against their exact expected field sets, so adding one fails here.
        """
        self.assertEqual(
            [f.name for f in dataclasses.fields(Resolution)],
            ["request", "chosen", "precedence", "considered"],
        )
        self.assertEqual(
            [f.name for f in dataclasses.fields(ProviderInstanceKey)],
            ["tenant_id", "dimension", "plugin_id", "interface_version"],
        )
        key = self._resolution().instance_key
        self.assertIsInstance(key, ProviderInstanceKey)
        self.assertEqual(hash(key), hash(self._resolution().instance_key))

    def test_two_tenants_never_share_a_key(self) -> None:
        """The isolation boundary. If this ever passes as equal, tenants share state."""
        self.assertNotEqual(
            self._resolution(tenant="instance-alpha").instance_key,
            self._resolution(tenant="instance-beta").instance_key,
        )

    def test_one_plugin_serving_two_dimensions_gets_two_keys(self) -> None:
        """``plugin_id`` is not unique on its own — a plugin maps to N descriptors (R3)."""
        self.assertNotEqual(
            self._resolution(dimension=Dimension.MEMORY_MANAGEMENT).instance_key,
            self._resolution(dimension=Dimension.CONTEXT_ASSEMBLY).instance_key,
        )

    def test_two_plugins_never_share_a_key(self) -> None:
        self.assertNotEqual(
            self._resolution(plugin_id="harness_a_memory").instance_key,
            self._resolution(plugin_id="harnessb_memory").instance_key,
        )

    def test_two_interface_versions_never_share_a_key(self) -> None:
        self.assertNotEqual(
            self._resolution(version=InterfaceVersion(1, 0)).instance_key,
            self._resolution(version=InterfaceVersion(1, 1)).instance_key,
        )

    def test_equal_resolutions_produce_one_key(self) -> None:
        """Otherwise nothing would ever be reused and the cache could not exist."""
        self.assertEqual(self._resolution().instance_key, self._resolution().instance_key)
        self.assertEqual(
            len({self._resolution().instance_key, self._resolution().instance_key}), 1
        )

    def test_key_rejects_an_empty_tenant(self) -> None:
        with self.assertRaises(ValueError):
            ProviderInstanceKey(
                tenant_id="",
                dimension=Dimension.MEMORY_MANAGEMENT,
                plugin_id="p",
                interface_version=DEFAULT_INTERFACE_VERSION,
            )

    def test_key_rejects_a_non_dimension(self) -> None:
        with self.assertRaises(ValueError):
            ProviderInstanceKey(
                tenant_id="t",
                dimension=cast(Dimension, "memory_management"),
                plugin_id="p",
                interface_version=DEFAULT_INTERFACE_VERSION,
            )

    def test_for_resolution_refuses_a_descriptor(self) -> None:
        """A descriptor has no tenant, so deriving from one would silently lose it."""
        with self.assertRaises(ValueError):
            ProviderInstanceKey.for_resolution(
                cast(Resolution, _descriptor("harness_a_memory", HARNESS_A))
            )


# ---------------------------------------------------------------------------
# 3. The reference resolver — the executable specification
# ---------------------------------------------------------------------------


class ReferenceResolver:
    """Satisfies every resolution obligation exercised by this module.

    Written as the compliant half of the fixture, and readable as the spec: the
    precedence chain is the shape of ``resolve()``.
    """

    def __init__(
        self,
        descriptors: tuple[PluginDescriptor, ...],
        routes: tuple[RouteRule, ...] = (),
    ) -> None:
        self._descriptors = tuple(descriptors)
        self._routes = tuple(routes)

    def candidates(self, dimension: Dimension) -> tuple[PluginDescriptor, ...]:
        return tuple(d for d in self._descriptors if d.dimension is dimension)

    def resolve(self, request: ResolutionRequest) -> Resolution:
        if not has_slot(request.dimension):
            raise ResolutionError(
                ResolutionFailure.NO_SLOT,
                f"{request.dimension.value} has no capability slot by argument",
                dimension=request.dimension,
            )

        pool = self.candidates(request.dimension)
        if not pool:
            raise ResolutionError(
                ResolutionFailure.NO_CANDIDATE,
                f"nothing registered for {request.dimension.value}",
                dimension=request.dimension,
            )

        usable, declined = self._partition(pool, request)

        # Rung 1 — explicit override.
        if request.explicit_plugin_id is not None:
            return self._bind_named(
                request, usable, declined, request.explicit_plugin_id, Precedence.EXPLICIT
            )

        # Rungs 2 and 3 — scoped route, then default route.
        for scoped, rung in (
            (True, Precedence.SCOPED_ROUTE),
            (False, Precedence.DEFAULT_ROUTE),
        ):
            route = self._route_for(request, scoped=scoped)
            if route is not None:
                return self._bind_named(
                    request, usable, declined, route.plugin_id, rung
                )

        # Rung 4 — sole candidate, or a classified failure.
        if len(usable) == 1:
            return Resolution(
                request=request,
                chosen=usable[0],
                precedence=Precedence.SOLE_CANDIDATE,
                considered=declined,
            )
        if not usable:
            raise ResolutionError(
                self._classify(declined),
                f"no usable candidate for {request.dimension.value}",
                dimension=request.dimension,
                considered=declined,
            )
        raise ResolutionError(
            ResolutionFailure.AMBIGUOUS,
            f"{len(usable)} compatible candidates for {request.dimension.value} and no "
            "route: " + ", ".join(sorted(d.plugin_id for d in usable)),
            dimension=request.dimension,
            considered=declined,
        )

    # -- helpers ---------------------------------------------------------

    def _partition(
        self, pool: tuple[PluginDescriptor, ...], request: ResolutionRequest
    ) -> tuple[tuple[PluginDescriptor, ...], tuple[DeclinedCandidate, ...]]:
        usable: list[PluginDescriptor] = []
        declined: list[DeclinedCandidate] = []
        for descriptor in pool:
            if not descriptor.interface_version.is_compatible_with(
                request.host_interface_version
            ):
                declined.append(
                    DeclinedCandidate(
                        descriptor,
                        DeclineReason.INCOMPATIBLE_INTERFACE,
                        f"declares {descriptor.interface_version}, host is "
                        f"{request.host_interface_version}",
                    )
                )
                continue
            missing = descriptor.missing(request.required_operations)
            if missing:
                declined.append(
                    DeclinedCandidate(
                        descriptor,
                        DeclineReason.OPERATION_UNSUPPORTED,
                        "missing " + ", ".join(sorted(missing)),
                    )
                )
                continue
            usable.append(descriptor)
        return tuple(usable), tuple(declined)

    def _route_for(
        self, request: ResolutionRequest, *, scoped: bool
    ) -> RouteRule | None:
        for route in self._routes:
            if route.dimension is not request.dimension:
                continue
            if scoped and route.tenant_id == request.identity.tenant_id:
                return route
            if not scoped and not route.is_scoped:
                return route
        return None

    def _bind_named(
        self,
        request: ResolutionRequest,
        usable: tuple[PluginDescriptor, ...],
        declined: tuple[DeclinedCandidate, ...],
        plugin_id: str,
        rung: Precedence,
    ) -> Resolution:
        for descriptor in usable:
            if descriptor.plugin_id == plugin_id:
                return Resolution(
                    request=request,
                    chosen=descriptor,
                    precedence=rung,
                    considered=tuple(
                        d for d in declined if d.descriptor.plugin_id != plugin_id
                    ),
                )
        # Named but unusable: report why rather than falling through to inference.
        for candidate in declined:
            if candidate.descriptor.plugin_id == plugin_id:
                failure = (
                    ResolutionFailure.INCOMPATIBLE_INTERFACE
                    if candidate.reason is DeclineReason.INCOMPATIBLE_INTERFACE
                    else ResolutionFailure.OPERATION_UNSUPPORTED
                )
                raise ResolutionError(
                    failure,
                    f"{plugin_id} was named but cannot serve: {candidate.detail}",
                    dimension=request.dimension,
                    considered=declined,
                )
        raise ResolutionError(
            ResolutionFailure.ROUTE_UNKNOWN,
            f"{plugin_id} is named for {request.dimension.value} but is not registered",
            dimension=request.dimension,
            considered=declined,
        )

    @staticmethod
    def _classify(
        declined: tuple[DeclinedCandidate, ...],
    ) -> ResolutionFailure:
        reasons = {d.reason for d in declined}
        if reasons == {DeclineReason.OPERATION_UNSUPPORTED}:
            return ResolutionFailure.OPERATION_UNSUPPORTED
        if reasons == {DeclineReason.INCOMPATIBLE_INTERFACE}:
            return ResolutionFailure.INCOMPATIBLE_INTERFACE
        return ResolutionFailure.NO_CANDIDATE


ResolverFactory = Callable[
    [tuple[PluginDescriptor, ...], tuple[RouteRule, ...]], PluginResolver
]


class ResolutionConformance(_ConformanceMixinBase):
    """The eleven obligations. A plain class — discovery must not instantiate it."""

    @abstractmethod
    def make_resolver(self) -> ResolverFactory:
        """Return a factory building a fresh resolver from descriptors and routes."""
        raise NotImplementedError

    # -- fixtures --------------------------------------------------------

    def _two_harnesses(self) -> tuple[PluginDescriptor, PluginDescriptor]:
        return (
            _descriptor("harness_a_memory", HARNESS_A),
            _descriptor("harnessb_memory", HARNESS_B),
        )

    def _resolver(self, descriptors, routes=()):  # type: ignore[no-untyped-def]
        return self.make_resolver()(tuple(descriptors), tuple(routes))

    # -- obligations -----------------------------------------------------

    def test_sole_candidate_binds(self) -> None:
        harness_a, _ = self._two_harnesses()
        resolution = self._resolver([harness_a]).resolve(_request())
        self.assertEqual(resolution.chosen.plugin_id, "harness_a_memory")
        self.assertEqual(resolution.precedence, Precedence.SOLE_CANDIDATE)

    def test_two_candidates_and_no_route_is_ambiguous(self) -> None:
        resolver = self._resolver(self._two_harnesses())
        with self.assertRaises(ResolutionError) as caught:
            resolver.resolve(_request())
        self.assertEqual(caught.exception.failure, ResolutionFailure.AMBIGUOUS)

    def test_default_route_chooses_between_harnesses(self) -> None:
        resolver = self._resolver(
            self._two_harnesses(),
            [RouteRule(Dimension.MEMORY_MANAGEMENT, "harnessb_memory")],
        )
        resolution = resolver.resolve(_request())
        self.assertEqual(resolution.chosen.harness, HARNESS_B)
        self.assertEqual(resolution.precedence, Precedence.DEFAULT_ROUTE)

    def test_scoped_route_beats_default_route(self) -> None:
        """A tenant-scoped route takes precedence over the default route."""
        resolver = self._resolver(
            self._two_harnesses(),
            [
                RouteRule(Dimension.MEMORY_MANAGEMENT, "harness_a_memory"),
                RouteRule(
                    Dimension.MEMORY_MANAGEMENT, "harnessb_memory", tenant_id="instance-beta"
                ),
            ],
        )
        self.assertEqual(
            resolver.resolve(_request(tenant="instance-alpha")).chosen.harness,
            HARNESS_A,
        )
        scoped = resolver.resolve(_request(tenant="instance-beta"))
        self.assertEqual(scoped.chosen.harness, HARNESS_B)
        self.assertEqual(scoped.precedence, Precedence.SCOPED_ROUTE)

    def test_explicit_override_beats_every_route(self) -> None:
        resolver = self._resolver(
            self._two_harnesses(),
            [RouteRule(Dimension.MEMORY_MANAGEMENT, "harness_a_memory")],
        )
        resolution = resolver.resolve(_request(explicit="harnessb_memory"))
        self.assertEqual(resolution.chosen.harness, HARNESS_B)
        self.assertEqual(resolution.precedence, Precedence.EXPLICIT)

    def test_unknown_route_is_classified_not_inferred(self) -> None:
        resolver = self._resolver(
            [_descriptor("harness_a_memory", HARNESS_A)],
            [RouteRule(Dimension.MEMORY_MANAGEMENT, "does_not_exist")],
        )
        with self.assertRaises(ResolutionError) as caught:
            resolver.resolve(_request())
        self.assertEqual(caught.exception.failure, ResolutionFailure.ROUTE_UNKNOWN)

    def test_incompatible_version_is_declined(self) -> None:
        resolver = self._resolver(
            [_descriptor("old", HARNESS_A, version=InterfaceVersion(1, 9))]
        )
        with self.assertRaises(ResolutionError) as caught:
            resolver.resolve(_request())
        self.assertEqual(
            caught.exception.failure, ResolutionFailure.INCOMPATIBLE_INTERFACE
        )

    def test_missing_operation_is_declined(self) -> None:
        resolver = self._resolver(
            [
                _descriptor(
                    "partial",
                    HARNESS_A,
                    operations=MEMORY_OPS - {"prune_sessions"},
                )
            ]
        )
        with self.assertRaises(ResolutionError) as caught:
            resolver.resolve(_request(operations=MEMORY_OPS))
        self.assertEqual(
            caught.exception.failure, ResolutionFailure.OPERATION_UNSUPPORTED
        )

    def test_partial_implementation_still_serves_what_it_has(self) -> None:
        """Per-operation declarations keep a partial provider usable."""
        resolver = self._resolver(
            [
                _descriptor(
                    "partial",
                    HARNESS_A,
                    operations=MEMORY_OPS - {"prune_sessions"},
                )
            ]
        )
        resolution = resolver.resolve(
            _request(operations=MEMORY_OPS - {"prune_sessions"})
        )
        self.assertEqual(resolution.chosen.plugin_id, "partial")

    def test_no_slot_dimension_is_classified(self) -> None:
        with mock.patch.dict(SLOTS, {Dimension.OBSERVABILITY: None}):
            resolver = self._resolver([])
            with self.assertRaises(ResolutionError) as caught:
                resolver.resolve(_request(dimension=Dimension.OBSERVABILITY))
        self.assertEqual(caught.exception.failure, ResolutionFailure.NO_SLOT)

    def test_registry_is_not_mutated_by_resolving(self) -> None:
        """A binding is exclusive, but resolving must not prune the registry."""
        resolver = self._resolver(
            self._two_harnesses(),
            [RouteRule(Dimension.MEMORY_MANAGEMENT, "harness_a_memory")],
        )
        before = resolver.candidates(Dimension.MEMORY_MANAGEMENT)
        resolver.resolve(_request())
        after = resolver.candidates(Dimension.MEMORY_MANAGEMENT)
        self.assertEqual(
            {d.plugin_id for d in before},
            {d.plugin_id for d in after},
            "resolving must not remove or disable competing candidates",
        )


class ReferenceResolverCase(ResolutionConformance, unittest.TestCase):
    def make_resolver(self) -> ResolverFactory:
        return lambda descriptors, routes: ReferenceResolver(descriptors, routes)


class ReferenceResolverSatisfiesTheProtocol(unittest.TestCase):
    def test_structural_conformance(self) -> None:
        self.assertIsInstance(ReferenceResolver((), ()), PluginResolver)


# ---------------------------------------------------------------------------
# 3b. The host's provider cache
# ---------------------------------------------------------------------------
#
# Resolution stops at the descriptor (R9), so the host instantiates and caches. That
# cache is the one host action that can defeat tenant isolation after resolution has
# already succeeded, and it is not reachable from any dimension's contract. What is
# reachable is `Resolution.instance_key`, so the obligation is stated there and checked
# here, against a host-shaped object the test supplies.
#
# The kit does not model host lifecycle and this does not start: `ProviderCache` is
# fixture-local, not exported from `common/`. A host that caches provider instances can
# run this against its own cache; a host that does not cache has nothing to run.


@runtime_checkable
class ProviderCache(Protocol):
    """The one host behaviour the contract constrains: what a cached instance is keyed by."""

    def get(self, resolution: Resolution) -> object:
        """Return the provider instance serving ``resolution``, building it if absent."""
        ...


ProviderFactory = Callable[[Resolution], object]
ProviderCacheFactory = Callable[[ProviderFactory], ProviderCache]


class ReferenceProviderCache:
    """Keys by the contract key and nothing narrower. The compliant half of the fixture.

    ``_key`` is a separate method so a non-compliant cache can override that alone. The
    key is the whole subject here; ``get`` is bookkeeping.
    """

    def __init__(self, build: ProviderFactory) -> None:
        self._build = build
        #: Keyed by ``object`` rather than ``ProviderInstanceKey`` because widening is
        #: allowed — a host may key by its own richer record and still conform.
        self._instances: dict[object, object] = {}

    def _key(self, resolution: Resolution) -> object:
        return resolution.instance_key

    def get(self, resolution: Resolution) -> object:
        key = self._key(resolution)
        if key not in self._instances:
            self._instances[key] = self._build(resolution)
        return self._instances[key]


class ProviderCacheConformance(_ConformanceMixinBase):
    """A plain class — discovery must not instantiate it.

    Both halves are asserted, because each alone is trivially satisfiable. A cache that
    never reuses anything is perfectly isolated and perfectly useless; a cache that
    always reuses is efficient and unsafe. Only the pair says anything.

    Separation is required per key member. Reuse is required only for *equal*
    resolutions, because widening the key is explicitly allowed — a host may separate
    further and still conform, so no test may demand sharing across differing requests.
    Eviction is out of scope: the reuse test builds twice with nothing in between.
    """

    @abstractmethod
    def make_cache(self) -> ProviderCacheFactory:
        """Return a factory building a fresh cache from a provider-building callable."""
        raise NotImplementedError

    # -- fixtures --------------------------------------------------------

    def _cache(self) -> ProviderCache:
        return self.make_cache()(lambda resolution: object())

    def _resolution(
        self,
        *,
        tenant: str = "instance-alpha",
        plugin_id: str = "harness_a_memory",
        dimension: Dimension = Dimension.MEMORY_MANAGEMENT,
        version: InterfaceVersion = DEFAULT_INTERFACE_VERSION,
    ) -> Resolution:
        operations = (
            CONTEXT_OPS if dimension is Dimension.CONTEXT_ASSEMBLY else MEMORY_OPS
        )
        return Resolution(
            request=_request(tenant=tenant, dimension=dimension),
            chosen=_descriptor(
                plugin_id,
                HARNESS_A,
                dimension=dimension,
                version=version,
                operations=operations,
            ),
            precedence=Precedence.SOLE_CANDIDATE,
        )

    def _assert_separated(self, first: Resolution, second: Resolution, why: str) -> None:
        cache = self._cache()
        self.assertIsNot(cache.get(first), cache.get(second), why)

    # -- obligations -----------------------------------------------------

    def test_an_equal_resolution_reuses_one_instance(self) -> None:
        """Without this the separation tests below are vacuous."""
        cache = self._cache()
        self.assertIs(
            cache.get(self._resolution()),
            cache.get(self._resolution()),
            "a cache that never reuses is not a cache, and makes isolation meaningless",
        )

    def test_a_second_tenant_never_shares_an_instance(self) -> None:
        """The isolation boundary. A shared instance carries the first tenant's state."""
        self._assert_separated(
            self._resolution(tenant="instance-alpha"),
            self._resolution(tenant="instance-beta"),
            "two tenants were served the same provider instance",
        )

    def test_one_plugin_serving_two_dimensions_gets_two_instances(self) -> None:
        """``plugin_id`` is not unique on its own: N dimensions means N descriptors (R3)."""
        self._assert_separated(
            self._resolution(dimension=Dimension.MEMORY_MANAGEMENT),
            self._resolution(dimension=Dimension.CONTEXT_ASSEMBLY),
            "one plugin's two dimensions were served the same provider instance",
        )

    def test_a_second_plugin_never_shares_an_instance(self) -> None:
        self._assert_separated(
            self._resolution(plugin_id="harness_a_memory"),
            self._resolution(plugin_id="harnessb_memory"),
            "two plugins were served the same provider instance",
        )

    def test_a_second_interface_version_never_shares_an_instance(self) -> None:
        """Two registered versions of one plugin are two implementations."""
        self._assert_separated(
            self._resolution(version=InterfaceVersion(1, 0)),
            self._resolution(version=InterfaceVersion(1, 1)),
            "two interface versions were served the same provider instance",
        )


class ReferenceProviderCacheCase(ProviderCacheConformance, unittest.TestCase):
    def make_cache(self) -> ProviderCacheFactory:
        return lambda build: ReferenceProviderCache(build)


class ReferenceProviderCacheSatisfiesTheProtocol(unittest.TestCase):
    def test_structural_conformance(self) -> None:
        self.assertIsInstance(
            ReferenceProviderCache(lambda resolution: object()), ProviderCache
        )


# ---------------------------------------------------------------------------
# 4. Discrimination
# ---------------------------------------------------------------------------


class ResolutionDiscriminationTests(unittest.TestCase):
    """The load-bearing tests. If the fixture is toothless, only these fail."""

    def _run(self, factory) -> unittest.TestResult:  # type: ignore[no-untyped-def]
        class _KnownBadCase(ResolutionConformance, unittest.TestCase):
            def make_resolver(self) -> ResolverFactory:
                return cast(ResolverFactory, factory)

        return run_conformance_case(_KnownBadCase)

    def _failed_names(self, result: unittest.TestResult) -> set[str]:
        return {test.id().rsplit(".", 1)[-1].split(" ")[0] for test, _ in result.failures}

    def _all_bad_names(self, result: unittest.TestResult) -> set[str]:
        """Failures and errors both count: a stub that explodes has also not conformed."""
        return self._failed_names(result) | {
            test.id().rsplit(".", 1)[-1].split(" ")[0] for test, _ in result.errors
        }

    def test_guessing_when_ambiguous_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_resolution import GuessesWhenAmbiguous

        result = self._run(lambda d, r: GuessesWhenAmbiguous(d, r))
        self.assertIn(
            "test_two_candidates_and_no_route_is_ambiguous", self._all_bad_names(result)
        )

    def test_ignoring_a_scoped_route_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_resolution import IgnoresScopedRoute

        result = self._run(lambda d, r: IgnoresScopedRoute(d, r))
        self.assertIn("test_scoped_route_beats_default_route", self._all_bad_names(result))

    def test_falling_through_on_an_unknown_route_is_caught(self) -> None:
        """A named but unknown route must not silently fall back."""
        from harness_sdk.conformance.noncompliant_resolution import FallsThroughOnUnknownRoute

        result = self._run(lambda d, r: FallsThroughOnUnknownRoute(d, r))
        self.assertIn(
            "test_unknown_route_is_classified_not_inferred", self._all_bad_names(result)
        )

    def test_ignoring_required_operations_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_resolution import IgnoresRequiredOperations

        result = self._run(lambda d, r: IgnoresRequiredOperations(d, r))
        self.assertIn("test_missing_operation_is_declined", self._all_bad_names(result))

    def test_disabling_competitors_is_caught(self) -> None:
        """Resolution must leave competing candidates available."""
        from harness_sdk.conformance.noncompliant_resolution import DisablesCompetitors

        result = self._run(lambda d, r: DisablesCompetitors(d, r))
        self.assertIn(
            "test_registry_is_not_mutated_by_resolving", self._all_bad_names(result)
        )

    def test_the_reference_resolver_passes_everything(self) -> None:
        result = self._run(lambda d, r: ReferenceResolver(d, r))
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])
        self.assertTrue(result.wasSuccessful())


class ProviderCacheDiscriminationTests(unittest.TestCase):
    """Three caches, each dropping one key member, each observed failing its own test."""

    def _run(self, factory) -> unittest.TestResult:  # type: ignore[no-untyped-def]
        class _KnownBadCase(ProviderCacheConformance, unittest.TestCase):
            def make_cache(self) -> ProviderCacheFactory:
                return cast(ProviderCacheFactory, factory)

        return run_conformance_case(_KnownBadCase)

    def _bad_names(self, result: unittest.TestResult) -> set[str]:
        return {
            test.id().rsplit(".", 1)[-1].split(" ")[0]
            for test, _ in (*result.failures, *result.errors)
        }

    def test_sharing_an_instance_across_tenants_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_resolution import CachesAcrossTenants

        result = self._run(lambda build: CachesAcrossTenants(build))
        names = self._bad_names(result)
        self.assertIn("test_a_second_tenant_never_shares_an_instance", names)
        self.assertNotIn(
            "test_an_equal_resolution_reuses_one_instance",
            names,
            "surgical: this cache caches correctly, it just isolates nothing",
        )

    def test_sharing_an_instance_across_dimensions_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_resolution import CachesAcrossDimensions

        result = self._run(lambda build: CachesAcrossDimensions(build))
        names = self._bad_names(result)
        self.assertIn("test_one_plugin_serving_two_dimensions_gets_two_instances", names)
        self.assertNotIn(
            "test_a_second_tenant_never_shares_an_instance",
            names,
            "surgical: this cache is tenant-safe and still collides on dimension",
        )

    def test_a_cache_that_never_caches_is_caught(self) -> None:
        """Otherwise every separation obligation above could be passed by doing nothing."""
        from harness_sdk.conformance.noncompliant_resolution import NeverCaches

        result = self._run(lambda build: NeverCaches(build))
        names = self._bad_names(result)
        self.assertIn("test_an_equal_resolution_reuses_one_instance", names)
        self.assertEqual(
            names,
            {"test_an_equal_resolution_reuses_one_instance"},
            "a cache that never caches passes every separation test — that is the point",
        )

    def test_the_reference_cache_passes_everything(self) -> None:
        result = self._run(lambda build: ReferenceProviderCache(build))
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])
        self.assertTrue(result.wasSuccessful())


if __name__ == "__main__":
    unittest.main()
