"""Context assembly for bounded model requests inside the agent loop.

This capability owns stable prompt rendering, ordered turn-context rendering,
normalized message projection, complete tool declarations, and input-budget
enforcement for one model invocation. It operates on live request history,
prompt parts, contribution priorities, and token state. These values remain
inside the loop, so the capability is substituted in process rather than
expressed as a remote call.

This module defines ``CAPABILITY_CONTEXT_ASSEMBLY = "context_assembly"`` and
its data model and binding. It reuses
``harness_sdk/model/message.py:Message`` rather than defining a second
message representation. A host-owned adapter converts foreign history and
current input to fresh ``Message`` objects before constructing ``MessageEntry``;
the provider never receives harness-shaped dictionaries. The adapter maps
roles and content blocks, parses tool arguments, preserves call/result
correlation, validates the result, and raises ``MessageNormalizationError``
when conversion would silently change semantics. Provider, timestamp,
diagnostic, and replay fields stay in a host sidecar keyed by ``source_id`` or
are reported as discarded; they are not placed in ``Message.metadata``
(``harness_sdk/model/message.py:78-113``).

Normative contract
------------------

Context assembly is a one-request projection. Core supplies an assembly scope,
normalized history and current input, stable prompt parts, resolved instruction
documents, authorized turn contributions, complete model-visible tool
definitions, and an optional input-token budget. The provider renders, places,
orders, and budgets those records and returns a fresh system prompt, message
projection, unchanged tool declarations, component token estimate, and explicit
truncation or omission records.

The input budget covers the rendered system prompt, every returned ordinary
message, and every returned full tool definition. Required records, the current
input, tool declarations, and tool-call/result structure may not be shortened
or omitted. If the minimum valid projection cannot fit,
``ContextBudgetExceededError`` is raised. Session loading, continuation
decisions, attachment resolution, memory retrieval and compaction, persistence,
tool execution, model selection, transport, and provider request controls remain
outside this capability.

All input records and nested containers are read-only at the seam. Results use
fresh ``Message`` and block objects. History order is preserved; contributions
may appear before history or before the current input; the current input appears
exactly once as the final ordinary message. A tool call and its correlated
results form an atomic ordering group.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
``StrEnum`` classifications, and typed exceptions; ``protocol`` carries the
``@runtime_checkable`` Protocol definitions. This module re-exports both in
full, so every existing import path
(``harness_sdk.substitution.context_assembly.X``) continues to
resolve exactly as it did when this capability was one file.
``@dataclass(frozen=True)`` records and tuples express immutable record
boundaries; ``StrEnum`` values express the normative classifications; and
``JsonValue`` expresses tool schemas without an unshaped ``Any``. The enclosed
ratified ``Message`` remains a mutable dataclass, so deep non-mutation is a
behavioral provider obligation rather than a property conferred by the frozen
wrapper.

``ContextAssemblyProvider`` is a structural ``Protocol``. Implementations need
not inherit from it. ``@runtime_checkable`` checks member presence only; the
conformance fixture checks nested non-mutation, ordering, complete-surface
accounting, unchanged tool declarations, and typed budget failure.

``async def``, tuple, dataclass, exception, enum, module, and class names are
Python binding choices. Another language may use equivalent records, ordered
collections, futures, and tagged errors. The record fields, normalization
boundary, ownership split, ordering, retention, complete budget surface, and
failure distinctions are normative.
"""

from __future__ import annotations

from harness_sdk.substitution.context_assembly.models import (
    CAPABILITY_CONTEXT_ASSEMBLY,
    AdjustmentAction,
    AssemblyRequest,
    AssemblyResult,
    AssemblyScope,
    CacheStability,
    ContextAdjustment,
    ContextAssemblyError,
    ContextAuthority,
    ContextBudget,
    ContextBudgetExceededError,
    ContextContribution,
    DynamicContextRequest,
    DynamicContextResult,
    InstructionContextRequest,
    InstructionContextResult,
    InstructionDisposition,
    InstructionDocument,
    InstructionLimits,
    JsonValue,
    MessageBuildRequest,
    MessageBuildResult,
    MessageEntry,
    MessageNormalizationError,
    MessagePlacement,
    NormalizationDiagnostic,
    NormalizationDisposition,
    PromptPart,
    RenderedPrompt,
    RetentionPolicy,
    SystemPromptRequest,
    TokenEstimate,
    ToolDefinition,
    TurnContextRequest,
    TurnContextResult,
)
from harness_sdk.substitution.context_assembly.protocol import (
    ContextAssemblyProvider,
    ContextContributionsProvider,
    ContextInstructionsProvider,
)

__all__ = [
    "CAPABILITY_CONTEXT_ASSEMBLY",
    "AdjustmentAction",
    "AssemblyRequest",
    "AssemblyResult",
    "AssemblyScope",
    "CacheStability",
    "ContextAdjustment",
    "ContextAssemblyError",
    "ContextAssemblyProvider",
    "ContextAuthority",
    "ContextBudget",
    "ContextBudgetExceededError",
    "ContextContribution",
    "ContextContributionsProvider",
    "ContextInstructionsProvider",
    "DynamicContextRequest",
    "DynamicContextResult",
    "InstructionContextRequest",
    "InstructionContextResult",
    "InstructionDisposition",
    "InstructionDocument",
    "InstructionLimits",
    "JsonValue",
    "MessageBuildRequest",
    "MessageBuildResult",
    "MessageEntry",
    "MessageNormalizationError",
    "MessagePlacement",
    "NormalizationDiagnostic",
    "NormalizationDisposition",
    "PromptPart",
    "RenderedPrompt",
    "RetentionPolicy",
    "SystemPromptRequest",
    "TokenEstimate",
    "ToolDefinition",
    "TurnContextRequest",
    "TurnContextResult",
]
