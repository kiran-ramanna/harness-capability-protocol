"""Data models for the context-assembly capability.

See the package docstring (``harness_sdk.substitution.context_assembly``)
for the normative contract. This module holds the capability constant, closed
classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeAlias

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.model.message import Message

CAPABILITY_CONTEXT_ASSEMBLY = "context_assembly"


JsonValue: TypeAlias = (
    "str"
    " | int"
    " | float"
    " | bool"
    " | None"
    " | Mapping[str, JsonValue]"
    " | tuple[JsonValue, ...]"
)


class CacheStability(StrEnum):
    """Earliest scope at which rendered bytes may change."""

    STABLE = "stable"
    SESSION = "session"
    TURN = "turn"


class RetentionPolicy(StrEnum):
    """Permitted treatment of one source under input-token pressure."""

    REQUIRED = "required"
    TRUNCATABLE = "truncatable"
    DROPPABLE = "droppable"


class ContextAuthority(StrEnum):
    """Whether contributed text is instruction or untrusted contextual data."""

    INSTRUCTION = "instruction"
    DATA = "data"


class MessagePlacement(StrEnum):
    """Position of one entry in the ordinary-message projection."""

    BEFORE_HISTORY = "before_history"
    HISTORY = "history"
    BEFORE_CURRENT_INPUT = "before_current_input"
    CURRENT_INPUT = "current_input"


class InstructionDisposition(StrEnum):
    """Discovery-time outcome for one instruction source."""

    INCLUDED = "included"
    TRUNCATED = "truncated"
    OMITTED = "omitted"


class NormalizationDisposition(StrEnum):
    """Treatment of one foreign field at the message-normalization boundary."""

    TRANSFORMED = "transformed"
    DISCARDED = "discarded"
    SIDECAR = "sidecar"


class AdjustmentAction(StrEnum):
    """Assembly-time change applied to one source."""

    TRUNCATED = "truncated"
    OMITTED = "omitted"


class ContextAssemblyError(Exception):
    """Base error for context normalization, assembly, and invariant failures."""


class MessageNormalizationError(ContextAssemblyError):
    """Foreign message data cannot be converted without changing semantics."""


class ContextBudgetExceededError(ContextAssemblyError):
    """Required model-input material cannot fit the declared input budget."""


@dataclass(frozen=True)
class AssemblyScope:
    """Host-resolved identity and filesystem scope for one assembly.

    Identity is embedded rather than restated. ``agent_id``, ``session_id``, and
    ``turn_id`` remain readable as properties, so every existing reader keeps working and only
    construction sites moved. They are read-only by consequence: nothing can set a session id
    on a scope independently of the identity it belongs to, which is the invariant the change
    exists to establish.

    ``workspace_root`` and ``project_root`` stay here — they are this dimension's own
    concepts, naming the filesystem scope instruction discovery walks, and no identity record
    should carry them.
    """

    identity: ExecutionIdentity
    workspace_root: str | None = None
    project_root: str | None = None

    def __post_init__(self) -> None:
        # All three of agent, session and turn were required `str` before identity was
        # embedded. Context assembly is a one-request projection: it always happens
        # inside one turn served by one agent, so the requirement is real and is restored
        # here rather than silently relaxed by the identity record's optional members.
        if not self.identity.is_turn_scoped:
            raise ValueError("AssemblyScope.identity must name a session and a turn")
        if not self.identity.agent_id:
            raise ValueError("AssemblyScope.identity must name an agent")

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def turn_id(self) -> str | None:
        return self.identity.turn_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True)
class InstructionLimits:
    """Character bounds applied while discovering instruction documents."""

    max_characters_per_source: int | None = None
    max_total_characters: int | None = None


@dataclass(frozen=True)
class InstructionContextRequest:
    """Scope and discovery limits for workspace and project instructions."""

    scope: AssemblyScope
    limits: InstructionLimits = field(default_factory=InstructionLimits)


@dataclass(frozen=True)
class InstructionDocument:
    """One considered instruction source and its discovery-time disposition."""

    source_id: str
    content: str
    original_characters: int
    priority: int = 0
    cache_stability: CacheStability = CacheStability.SESSION
    retention: RetentionPolicy = RetentionPolicy.TRUNCATABLE
    disposition: InstructionDisposition = InstructionDisposition.INCLUDED


@dataclass(frozen=True)
class InstructionContextResult:
    """Ordered instruction documents considered for the requested scope."""

    documents: tuple[InstructionDocument, ...] = ()


@dataclass(frozen=True)
class PromptPart:
    """One host-resolved source of stable or session-scoped instructions."""

    source_id: str
    content: str
    priority: int = 0
    cache_stability: CacheStability = CacheStability.STABLE
    retention: RetentionPolicy = RetentionPolicy.REQUIRED


@dataclass(frozen=True)
class SystemPromptRequest:
    """Ordered prompt parts and discovered instruction documents."""

    scope: AssemblyScope
    parts: tuple[PromptPart, ...] = ()
    instructions: tuple[InstructionDocument, ...] = ()


@dataclass(frozen=True)
class RenderedPrompt:
    """Rendered system-prompt bytes and their contributing source identities."""

    content: str
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContextContribution:
    """One authorized, composable source of per-turn model context."""

    source_id: str
    content: str
    placement: MessagePlacement = MessagePlacement.BEFORE_CURRENT_INPUT
    priority: int = 0
    cache_stability: CacheStability = CacheStability.TURN
    retention: RetentionPolicy = RetentionPolicy.DROPPABLE
    authority: ContextAuthority = ContextAuthority.DATA


@dataclass(frozen=True)
class TurnContextRequest:
    """Current input and authorized candidates for turn-context contribution."""

    scope: AssemblyScope
    current_input: Message
    candidates: tuple[ContextContribution, ...] = ()


@dataclass(frozen=True)
class TurnContextResult:
    """Ordered context contributions selected for one turn."""

    contributions: tuple[ContextContribution, ...] = ()


@dataclass(frozen=True)
class NormalizationDiagnostic:
    """One foreign field transformed, discarded, or retained out of band."""

    source_id: str
    field: str
    disposition: NormalizationDisposition
    detail: str


@dataclass(frozen=True)
class MessageEntry:
    """Assembly metadata around one ratified ``Message``.

    This record deliberately carries no role or content fields. ``message`` is
    the sole message representation; the remaining fields describe its
    request-local source, placement, cache, retention, and normalization state.
    """

    source_id: str
    message: Message
    placement: MessagePlacement
    priority: int = 0
    cache_stability: CacheStability = CacheStability.SESSION
    retention: RetentionPolicy = RetentionPolicy.REQUIRED
    normalization_diagnostics: tuple[NormalizationDiagnostic, ...] = ()


@dataclass(frozen=True)
class DynamicContextRequest:
    """Ordered selected contributions to render as ordinary messages."""

    scope: AssemblyScope
    contributions: tuple[ContextContribution, ...] = ()


@dataclass(frozen=True)
class DynamicContextResult:
    """Rendered contribution messages with assembly metadata."""

    entries: tuple[MessageEntry, ...] = ()


@dataclass(frozen=True)
class MessageBuildRequest:
    """Normalized history, dynamic entries, and exactly one current input."""

    history: tuple[MessageEntry, ...]
    current_input: MessageEntry
    dynamic_context: DynamicContextResult = field(default_factory=DynamicContextResult)


@dataclass(frozen=True)
class MessageBuildResult:
    """Complete ordered ordinary-message projection, excluding system prompt."""

    entries: tuple[MessageEntry, ...] = ()


@dataclass(frozen=True)
class ToolDefinition:
    """One complete model-visible tool declaration; execution stays in core."""

    source_id: str
    name: str
    description: str
    input_schema: Mapping[str, JsonValue]


@dataclass(frozen=True)
class ContextBudget:
    """Maximum estimated input tokens for prompt, messages, and tools."""

    max_input_tokens: int


@dataclass(frozen=True)
class TokenEstimate:
    """Component-wise estimate for the complete model-input context."""

    system_prompt_tokens: int
    message_tokens: int
    tool_definition_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class ContextAdjustment:
    """One explicit assembly-time truncation or omission."""

    source_id: str
    action: AdjustmentAction
    original_tokens: int
    retained_tokens: int
    reason: str


@dataclass(frozen=True)
class AssemblyRequest:
    """Complete typed input to one context-assembly operation."""

    scope: AssemblyScope
    model: str
    system_prompt: RenderedPrompt
    messages: MessageBuildResult
    tools: tuple[ToolDefinition, ...] = ()
    budget: ContextBudget | None = None


@dataclass(frozen=True)
class AssemblyResult:
    """Complete bounded context for one model invocation."""

    system_prompt: str
    messages: tuple[Message, ...]
    tools: tuple[ToolDefinition, ...]
    estimate: TokenEstimate
    adjustments: tuple[ContextAdjustment, ...] = ()
