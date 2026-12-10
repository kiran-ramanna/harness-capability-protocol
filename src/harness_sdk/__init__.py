"""Harness Capability Protocol — capability contracts for agent harnesses.

Eleven dimensions of an agent harness, expressed as ``typing.Protocol``
capability contracts across three families:

* ``substitution`` — a host replaces part of the loop, in-process.
* ``federation``   — the harness calls out and picks the peer.
* ``adaptation``   — something else calls in; the wire format is fixed
  in both directions.

A conformance kit under ``harness_sdk.conformance`` proves an
implementation satisfies a contract.

Proposed, not ratified. No implementation is registered against these
contracts, and capability constants may change without a deprecation period
before 1.0.
"""

from __future__ import annotations

from harness_sdk.adaptation.protocol_adaptation import (
    CAPABILITY_ADAPTATION,
    ProtocolAdaptationProvider,
)
from harness_sdk.common.dimensions import (
    SLOTS,
    Dimension,
    capability_for,
    has_slot,
)
from harness_sdk.federation import (
    SubagentDelegationProvider,
    ToolEcosystemProvider,
)
from harness_sdk.federation.subagent_delegation import (
    CAPABILITY_SUBAGENT_DELEGATION,
)
from harness_sdk.model.message import Message
from harness_sdk.substitution import (
    CAPABILITY_CONTEXT_ASSEMBLY,
    CAPABILITY_CONTROL_SAFETY,
    CAPABILITY_DURABLE_STORAGE,
    CAPABILITY_EVALUATION,
    CAPABILITY_EXECUTION,
    CAPABILITY_MEMORY,
    CAPABILITY_OBSERVABILITY,
    CAPABILITY_TRAINING_BRIDGE,
    ContextAssemblyProvider,
    ControlSafetyProvider,
    DurableStorageProvider,
    EvaluationProvider,
    ExecutionEnvironmentProvider,
    MemoryManagementProvider,
    ModelSelectionProvider,
    ObservabilityProvider,
    TrainingBridgeProvider,
)

__version__ = "0.13.0"

__all__ = [
    "CAPABILITY_ADAPTATION",
    "CAPABILITY_CONTEXT_ASSEMBLY",
    "CAPABILITY_DURABLE_STORAGE",
    "CAPABILITY_CONTROL_SAFETY",
    "CAPABILITY_EVALUATION",
    "CAPABILITY_EXECUTION",
    "CAPABILITY_MEMORY",
    "CAPABILITY_OBSERVABILITY",
    "CAPABILITY_SUBAGENT_DELEGATION",
    "CAPABILITY_TRAINING_BRIDGE",
    "SLOTS",
    "ContextAssemblyProvider",
    "ControlSafetyProvider",
    "Dimension",
    "DurableStorageProvider",
    "EvaluationProvider",
    "ExecutionEnvironmentProvider",
    "Message",
    "MemoryManagementProvider",
    "ModelSelectionProvider",
    "ObservabilityProvider",
    "ProtocolAdaptationProvider",
    "SubagentDelegationProvider",
    "ToolEcosystemProvider",
    "TrainingBridgeProvider",
    "__version__",
    "capability_for",
    "has_slot",
]
