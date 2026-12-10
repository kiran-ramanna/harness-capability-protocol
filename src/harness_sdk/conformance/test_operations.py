"""Conformance for the operation registry.

The registry in ``harness_sdk/common/operations.py`` names every dimension's
operations as **strings**, which is what lets a plugin descriptor declare partial support.
Strings drift. The load-bearing test in this file walks each dimension's actual
``Protocol`` and asserts the registry names exactly the operations that exist — no more,
no fewer.

Without that check the registry is a second source of truth that looks authoritative and
quietly rots. With it, renaming an operation in a contract breaks a test in the same
commit.
"""

from __future__ import annotations

import importlib
import unittest
from typing import Protocol
from unittest import mock

from harness_sdk.common.dimensions import SLOTS, Dimension, has_slot
from harness_sdk.common.operations import (
    OPERATIONS,
    OperationSet,
    all_operations,
    core_operations,
    extension_names,
    missing_core,
    operation_set,
    satisfied_extensions,
    unknown_operations,
)

#: Dimension -> (module, core Protocol, {extension name: extension Protocol}).
#:
#: The extension mapping is filled in as each dimension is split. While it is empty
#: the union check below still applies, so the registry is verified against the contract
#: from the first commit; once a split is declared, the per-Protocol checks verify that the
#: *division* matches too. That is deliberately incremental — the stronger check arrives
#: with the split rather than blocking it.
CONTRACTS: dict[Dimension, tuple[str, str, dict[str, str]]] = {
    Dimension.CONTEXT_ASSEMBLY: (
        "harness_sdk.substitution.context_assembly",
        "ContextAssemblyProvider",
        {
            "instructions": "ContextInstructionsProvider",
            "contributions": "ContextContributionsProvider",
        },
    ),
    Dimension.MEMORY_MANAGEMENT: (
        "harness_sdk.substitution.memory_management",
        "MemoryManagementProvider",
        {
            "compaction": "MemoryCompactionProvider",
            "recall": "MemoryRecallProvider",
            "retention": "MemoryRetentionProvider",
            "learnings": "MemoryLearningsProvider",
        },
    ),
    Dimension.EXECUTION_ENVIRONMENT: (
        "harness_sdk.substitution.execution_environment",
        "ExecutionEnvironmentProvider",
        {"workspace_files": "ExecutionWorkspaceFilesProvider"},
    ),
    Dimension.CONTROL_SAFETY: (
        "harness_sdk.substitution.control_safety",
        "ControlSafetyProvider",
        {
            "actions": "ControlActionsProvider",
            "admission": "ControlAdmissionProvider",
            "run_control": "ControlRunProvider",
            "sanitization": "ControlSanitizationProvider",
        },
    ),
    Dimension.OBSERVABILITY: (
        "harness_sdk.substitution.observability",
        "ObservabilityProvider",
        {
            "lifecycle": "ObservabilityLifecycleProvider",
            "replay": "ObservabilityReplayProvider",
        },
    ),
    Dimension.TRAINING_BRIDGE: (
        "harness_sdk.substitution.training_bridge",
        "TrainingBridgeProvider",
        {
            "annotations": "TrainingAnnotationsProvider",
            "export": "TrainingExportProvider",
        },
    ),
    Dimension.MODEL_SELECTION: (
        "harness_sdk.substitution.model_selection",
        "ModelSelectionProvider",
        {
            "fallback": "ModelFallbackProvider",
            "reasoning": "ModelReasoningProvider",
            "credentials": "ModelCredentialsProvider",
        },
    ),
    # The one dimension whose split predates this registry: `ToolFederationProvider` is
    # the core (the federation half that crosses a process boundary) and
    # `ToolEcosystemProvider` extends it with the substitution half decided inside the
    # loop. That two-family division is why this dimension's verdict is PARTIAL, and it is
    # the shape every other dimension's split now follows.
    Dimension.TOOL_ECOSYSTEM: (
        "harness_sdk.federation.tool_ecosystem",
        "ToolFederationProvider",
        {"substitution": "ToolEcosystemProvider"},
    ),
    Dimension.PROTOCOL_ADAPTATION: (
        "harness_sdk.adaptation.protocol_adaptation",
        "ProtocolAdaptationProvider",
        {},
    ),
    Dimension.EVALUATION_REWARD: (
        "harness_sdk.substitution.evaluation_reward",
        "EvaluationProvider",
        {
            "reward": "EvaluationRewardProvider",
            "feedback": "EvaluationFeedbackProvider",
            "learning": "EvaluationLearningProvider",
        },
    ),
    Dimension.DURABLE_STORAGE: (
        "harness_sdk.substitution.durable_storage",
        "DurableStorageProvider",
        {"global_slot": "GlobalSlotProvider"},
    ),
    Dimension.SUBAGENT_DELEGATION: (
        "harness_sdk.federation.subagent_delegation",
        "SubagentDelegationProvider",
        {},
    ),
}


def own_operations(protocol: type) -> frozenset[str]:
    """Operations defined on ``protocol`` itself, not inherited from a base."""
    return frozenset(
        name
        for name, value in vars(protocol).items()
        if not name.startswith("_")
        and (callable(value) or isinstance(value, (staticmethod, classmethod)))
    )


def declared_operations(protocol: type) -> frozenset[str]:
    """Every operation on ``protocol``, including any it inherits from a base Protocol."""
    names: set[str] = set()
    for klass in protocol.__mro__:
        if klass in (object, Protocol):
            continue
        for name, value in vars(klass).items():
            if name.startswith("_"):
                continue
            if callable(value) or isinstance(value, (staticmethod, classmethod)):
                names.add(name)
    return frozenset(names)


class RegistryMatchesTheContractsTests(unittest.TestCase):
    """The reason this file exists."""

    def _protocols(self, dimension: Dimension):
        module_name, core_name, exts = CONTRACTS[dimension]
        module = importlib.import_module(module_name)
        return (
            module,
            getattr(module, core_name),
            {k: getattr(module, v) for k, v in exts.items()},
        )

    def test_registry_names_exactly_the_operations_that_exist(self) -> None:
        """Union check. Applies to every dimension, split or not."""
        for dimension in CONTRACTS:
            with self.subTest(dimension=dimension.value):
                _, core, exts = self._protocols(dimension)
                actual = declared_operations(core)
                for protocol in exts.values():
                    actual |= own_operations(protocol)
                registered = all_operations(dimension)
                self.assertEqual(
                    registered,
                    actual,
                    f"{dimension.value}: registry and contract disagree. "
                    f"only in registry={sorted(registered - actual)}, "
                    f"only in contract={sorted(actual - registered)}",
                )

    def test_a_declared_split_matches_the_registry_division(self) -> None:
        """Stronger check, applied wherever a dimension has been split.

        Verifies the division rather than the total: the core Protocol carries exactly the
        registry's core, and each extension Protocol exactly its own operations.
        """
        checked = 0
        for dimension in CONTRACTS:
            _, core, exts = self._protocols(dimension)
            if not exts:
                continue
            checked += 1
            with self.subTest(dimension=dimension.value, part="core"):
                self.assertEqual(own_operations(core), core_operations(dimension))
            registry = operation_set(dimension)
            with self.subTest(dimension=dimension.value, part="extension names"):
                self.assertEqual(set(exts), set(registry.extensions))
            for name, protocol in exts.items():
                with self.subTest(dimension=dimension.value, extension=name):
                    self.assertEqual(
                        own_operations(protocol), set(registry.extensions[name])
                    )
        self.assertGreater(checked, 0, "no dimension declares a split yet")

    def test_an_extension_protocol_also_satisfies_the_core(self) -> None:
        """Extensions extend: implementing one implies the core, so a host holding an
        extension reference can always call the core operations too."""
        for dimension in CONTRACTS:
            _, core, exts = self._protocols(dimension)
            for name, protocol in exts.items():
                with self.subTest(dimension=dimension.value, extension=name):
                    self.assertTrue(issubclass(protocol, core))

    def test_every_slot_bearing_dimension_is_registered(self) -> None:
        for dimension in Dimension:
            if not has_slot(dimension):
                continue
            with self.subTest(dimension=dimension.value):
                self.assertIn(dimension, OPERATIONS)
                self.assertIn(dimension, CONTRACTS)

    def test_a_slotless_dimension_is_rejected_by_the_registry(self) -> None:
        """Exercised against a synthetic slotless dimension, because a defensive
        branch nothing reaches is a branch that quietly stops working."""
        with mock.patch.dict(SLOTS, {Dimension.OBSERVABILITY: None}):
            with self.assertRaises(ValueError):
                operation_set(Dimension.OBSERVABILITY)
        self.assertIn(Dimension.EVALUATION_REWARD, OPERATIONS)
        self.assertEqual(
            operation_set(Dimension.EVALUATION_REWARD).core,
            frozenset({"judge"}),
        )


class OperationSetStructureTests(unittest.TestCase):
    def test_core_may_not_be_empty(self) -> None:
        with self.assertRaises(ValueError):
            OperationSet(core=frozenset())

    def test_an_extension_may_not_be_empty(self) -> None:
        with self.assertRaises(ValueError):
            OperationSet(core=frozenset({"a"}), extensions={"x": frozenset()})

    def test_an_extension_may_not_repeat_a_core_operation(self) -> None:
        with self.assertRaises(ValueError):
            OperationSet(core=frozenset({"a"}), extensions={"x": frozenset({"a"})})

    def test_two_extensions_may_not_share_an_operation(self) -> None:
        with self.assertRaises(ValueError):
            OperationSet(
                core=frozenset({"a"}),
                extensions={"x": frozenset({"b"}), "y": frozenset({"b"})},
            )

    def test_all_is_core_plus_every_extension(self) -> None:
        s = OperationSet(
            core=frozenset({"a"}),
            extensions={"x": frozenset({"b"}), "y": frozenset({"c", "d"})},
        )
        self.assertEqual(s.all, frozenset({"a", "b", "c", "d"}))

    def test_no_dimension_partitions_its_operations_incorrectly(self) -> None:
        """Core and extensions must be disjoint and together account for everything."""
        for dimension, ops in OPERATIONS.items():
            with self.subTest(dimension=dimension.value):
                union = set(ops.core)
                for name in ops.extensions:
                    union |= set(ops.extensions[name])
                self.assertEqual(union, set(ops.all))


class HelperTests(unittest.TestCase):
    MEM = Dimension.MEMORY_MANAGEMENT

    def test_unknown_operations_reports_only_the_unknown(self) -> None:
        self.assertEqual(
            unknown_operations(self.MEM, frozenset({"load_session", "compakt"})),
            frozenset({"compakt"}),
        )

    def test_missing_core_reports_only_absent_core(self) -> None:
        self.assertEqual(
            missing_core(self.MEM, frozenset({"load_session", "compact"})),
            frozenset({"save_session"}),
        )

    def test_satisfied_extensions_requires_the_whole_extension(self) -> None:
        core = core_operations(self.MEM)
        self.assertEqual(
            satisfied_extensions(self.MEM, core | {"assess_compaction"}), frozenset()
        )
        self.assertEqual(
            satisfied_extensions(self.MEM, core | {"assess_compaction", "compact"}),
            frozenset({"compaction"}),
        )

    def test_extension_names_are_stable_and_non_empty(self) -> None:
        for dimension in OPERATIONS:
            with self.subTest(dimension=dimension.value):
                for name in extension_names(dimension):
                    self.assertTrue(name.strip())

    def test_the_reference_harness_is_a_partial_implementation(self) -> None:
        """Memory's split exists because the reference harness has core, compaction and
        recall, and does not have retention or learnings."""
        reference_today = (
            all_operations(self.MEM)
            - {"prune_sessions", "persist_learning", "recall_learnings"}
        )
        self.assertEqual(missing_core(self.MEM, reference_today), frozenset())
        self.assertEqual(
            satisfied_extensions(self.MEM, reference_today),
            frozenset({"compaction", "recall"}),
        )


if __name__ == "__main__":
    unittest.main()
