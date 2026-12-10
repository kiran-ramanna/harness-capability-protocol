"""The closed slot id space, and which capability value owns each dimension.

Extracted from ``resolution.py`` so that ``operations.py`` and ``resolution.py`` can both
depend on it without either depending on the other. ``resolution.py`` re-exports
everything here, so ``from harness_sdk.common.resolution import Dimension``
keeps working.

A closed id space, rather than free capability strings, is what stops configuration and
code drifting apart.
"""

from __future__ import annotations

from enum import StrEnum


class Dimension(StrEnum):
    """The twelve dimensions, as slot ids. Values match the module file stems."""

    CONTEXT_ASSEMBLY = "context_assembly"
    MEMORY_MANAGEMENT = "memory_management"
    EXECUTION_ENVIRONMENT = "execution_environment"
    CONTROL_SAFETY = "control_safety"
    OBSERVABILITY = "observability"
    TRAINING_BRIDGE = "training_bridge"
    TOOL_ECOSYSTEM = "tool_ecosystem"
    MODEL_SELECTION = "model_selection"
    EVALUATION_REWARD = "evaluation_reward"
    PROTOCOL_ADAPTATION = "protocol_adaptation"
    SUBAGENT_DELEGATION = "subagent_delegation"
    DURABLE_STORAGE = "durable_storage"


#: Dimension -> the capability value that owns it, or ``None`` where a dimension
#: deliberately has no slot.
#:
#: ``tool_ecosystem`` and ``model_selection`` map onto capability values a harness
#: typically already has; they extend ``tools`` and ``llm`` rather than competing
#: with them. ``evaluation`` is the value for ``evaluation_reward``.
#:
#: ``subagent_delegation`` takes its own value rather than extending one. Running a
#: child agent is not a variety of tool use or of model invocation: a harness may have
#: both and still be unable to delegate, which is precisely the gap the dimension
#: closes.
#:
#: ``durable_storage`` likewise takes its own value rather than extending ``memory``.
#: ``memory`` serves conversation state and every record it holds is session-scoped;
#: a harness may implement it completely and still have nowhere to put a settings
#: document. Sharing the value would let one declaration answer for both.
SLOTS: dict[Dimension, str | None] = {
    Dimension.CONTEXT_ASSEMBLY: "context_assembly",
    Dimension.MEMORY_MANAGEMENT: "memory",
    Dimension.EXECUTION_ENVIRONMENT: "execution",
    Dimension.CONTROL_SAFETY: "control_safety",
    Dimension.OBSERVABILITY: "observability",
    Dimension.TRAINING_BRIDGE: "training_bridge",
    Dimension.TOOL_ECOSYSTEM: "tools",
    Dimension.MODEL_SELECTION: "llm",
    Dimension.PROTOCOL_ADAPTATION: "adaptation",
    Dimension.EVALUATION_REWARD: "evaluation",
    Dimension.SUBAGENT_DELEGATION: "subagent_delegation",
    Dimension.DURABLE_STORAGE: "durable_storage",
}


def capability_for(dimension: Dimension) -> str | None:
    """The capability value serving ``dimension``, or ``None`` if it has no slot."""
    return SLOTS[dimension]


def has_slot(dimension: Dimension) -> bool:
    """True when the dimension declares a capability constant."""
    return SLOTS[dimension] is not None


__all__ = ["SLOTS", "Dimension", "capability_for", "has_slot"]
