"""Capabilities substituted directly inside an agent loop.

No process boundary is crossed. A host implementation is called on the turn's
hot path and may receive live state such as ordered history, current token
counts, and assembled tool schemas. Moving this seam behind a remote call would
require exporting that transient state and would change its ownership.

Ten dimensions live in this family. The tool ecosystem spans substitution
and federation and is organized under ``federation``.
"""

from __future__ import annotations

from harness_sdk.substitution.context_assembly import (
    CAPABILITY_CONTEXT_ASSEMBLY,
    ContextAssemblyProvider,
)
from harness_sdk.substitution.control_safety import (
    CAPABILITY_CONTROL_SAFETY,
    ControlSafetyProvider,
)
from harness_sdk.substitution.durable_storage import (
    CAPABILITY_DURABLE_STORAGE,
    DurableStorageProvider,
)
from harness_sdk.substitution.evaluation_reward import (
    CAPABILITY_EVALUATION,
    EvaluationFeedbackProvider,
    EvaluationLearningProvider,
    EvaluationProvider,
    EvaluationRewardProvider,
)
from harness_sdk.substitution.execution_environment import (
    CAPABILITY_EXECUTION,
    ExecutionEnvironmentProvider,
)
from harness_sdk.substitution.memory_management import (
    CAPABILITY_MEMORY,
    MemoryLearningsProvider,
    MemoryManagementProvider,
)
from harness_sdk.substitution.model_selection import ModelSelectionProvider
from harness_sdk.substitution.observability import (
    CAPABILITY_OBSERVABILITY,
    ObservabilityProvider,
)
from harness_sdk.substitution.training_bridge import (
    CAPABILITY_TRAINING_BRIDGE,
    TrainingBridgeProvider,
)

__all__ = [
    "CAPABILITY_CONTEXT_ASSEMBLY",
    "CAPABILITY_DURABLE_STORAGE",
    "CAPABILITY_CONTROL_SAFETY",
    "CAPABILITY_EVALUATION",
    "CAPABILITY_EXECUTION",
    "CAPABILITY_MEMORY",
    "CAPABILITY_OBSERVABILITY",
    "CAPABILITY_TRAINING_BRIDGE",
    "ContextAssemblyProvider",
    "DurableStorageProvider",
    "ControlSafetyProvider",
    "EvaluationFeedbackProvider",
    "EvaluationLearningProvider",
    "EvaluationProvider",
    "EvaluationRewardProvider",
    "ExecutionEnvironmentProvider",
    "MemoryLearningsProvider",
    "MemoryManagementProvider",
    "ModelSelectionProvider",
    "ObservabilityProvider",
    "TrainingBridgeProvider",
]
