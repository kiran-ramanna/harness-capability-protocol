"""Data models for the memory-management capability.

See the package docstring (``harness_sdk.substitution.memory_management``)
for the normative contract. This module holds the capability constant, closed
classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeAlias

from harness_sdk.common.artifact import ArtifactLifetime, ArtifactReference
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.learning import Learning, LearningApplicability
from harness_sdk.model.message import Message

CAPABILITY_MEMORY = "memory"


JsonValue: TypeAlias = (
    "str"
    " | int"
    " | float"
    " | bool"
    " | None"
    " | Mapping[str, JsonValue]"
    " | tuple[JsonValue, ...]"
)


class SnapshotDurability(StrEnum):
    """Failure boundary survived by one committed session snapshot."""

    TRANSIENT = "transient"
    DURABLE = "durable"


class CompactionTrigger(StrEnum):
    """Reason token pressure is being evaluated."""

    PROACTIVE = "proactive"
    CONTEXT_REJECTION = "context_rejection"
    MANUAL = "manual"


class TokenCountSource(StrEnum):
    """Count selected to govern one compaction decision."""

    OBSERVED = "observed"
    ESTIMATED = "estimated"


class CompactionDisposition(StrEnum):
    """Effect of one compaction operation on canonical state."""

    NOT_NEEDED = "not_needed"
    COMPACTED = "compacted"
    NO_REDUCTION = "no_reduction"


class RetentionCause(StrEnum):
    """Declared bound that selected a session segment for removal."""

    AGE = "age"
    COUNT = "count"
    STORAGE_BUDGET = "storage_budget"


class MemoryManagementError(Exception):
    """Base error for session, compaction, recall, and retention failures."""


class SessionStateError(MemoryManagementError):
    """Session state is malformed, inconsistent, or not losslessly normalizable."""


class SessionConflictError(MemoryManagementError):
    """The supplied expected revision does not match committed state."""


class SessionPersistenceError(MemoryManagementError):
    """The provider could not achieve the requested snapshot durability."""


class CompactionError(MemoryManagementError):
    """The provider could not produce a valid canonical replacement state."""


class RecallError(MemoryManagementError):
    """Durable profile or search retrieval failed."""


class RetentionError(MemoryManagementError):
    """A retention sweep could not preserve protection or lineage obligations."""


@dataclass(frozen=True)
class SessionReference:
    """Host-resolved logical session and optional current storage segment.

    Identity is embedded rather than restated. ``session_id`` and ``agent_id`` remain
    readable as properties, so every existing reader keeps working and only construction
    sites moved. They are read-only by consequence: nothing can set a session id on a
    reference independently of the identity it belongs to, which is the invariant the
    change exists to establish.

    ``segment_id`` stays here — it is memory's own concept, naming one storage segment of
    a logical session, and no other dimension has it.
    """

    identity: ExecutionIdentity
    segment_id: str | None = None

    def __post_init__(self) -> None:
        # `session_id` was a required `str` before identity was embedded. On
        # `ExecutionIdentity` it is optional by design, because not every operation is
        # session-scoped — so without this check the migration would silently widen this
        # dimension's contract. Restoring it keeps the change shape-only.
        if not self.identity.session_id:
            raise ValueError("SessionReference.identity must name a session")

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True)
class SessionLineage:
    """Logical session identity and its current continuation segment."""

    session_id: str
    segment_id: str
    parent_segment_id: str | None = None


@dataclass(frozen=True)
class HistoryEntry:
    """Durable entry identity around one ratified normalized message."""

    entry_id: str
    message: Message


@dataclass(frozen=True)
class ContinuationState:
    """Schema-versioned harness runtime state stored beside message history."""

    schema_id: str
    schema_version: int
    payload: Mapping[str, JsonValue]


@dataclass(frozen=True)
class CompactionState:
    """Cross-turn state that affects later pressure decisions and continuity."""

    last_input_tokens: int | None = None
    consecutive_failures: int = 0
    compaction_count: int = 0


@dataclass(frozen=True)
class SessionState:
    """Canonical continuation state before storage revision metadata is added."""

    lineage: SessionLineage
    history: tuple[HistoryEntry, ...]
    continuation: ContinuationState
    compaction: CompactionState = field(default_factory=CompactionState)


@dataclass(frozen=True)
class SessionSnapshot:
    """One atomically committed session state."""

    state: SessionState
    revision: str
    durability: SnapshotDurability
    saved_at_ms: int | None = None


@dataclass(frozen=True)
class SessionLoadRequest:
    """Logical session lookup and minimum acceptable durability."""

    session: SessionReference
    minimum_durability: SnapshotDurability


@dataclass(frozen=True)
class SessionLoadResult:
    """Fresh atomic snapshot, or no snapshot when the session is absent."""

    snapshot: SessionSnapshot | None = None


@dataclass(frozen=True)
class SessionSaveRequest:
    """Complete replacement state, who it belongs to, and the concurrency requirement.

    ``session`` mirrors :attr:`SessionLoadRequest.session` and is **required**. Before it
    existed this request was ``{state, required_durability, expected_revision}``, and no
    tenant — no identity of any kind — was reachable from it: ``state.lineage`` is
    ``{session_id, segment_id, parent_segment_id}``. So the dimension handed a provider a
    tenant on the read path and withheld it on the write path, and a provider could not
    scope a write by tenant however much it wanted to.

    In one process that was survivable on a deployment assumption — one store instance per
    tenant — but the assumption is not shippable to independently written services, where
    it amounts to requiring a process per tenant. Over a network the old payload reached a
    multi-tenant store with no tenant in it, so two tenants minting the same ``session_id``
    collided in a store the caller does not own.

    **Identity belongs on the request, not in the state.** Widening ``SessionLineage``
    would have been the smaller diff and the wrong one: lineage lives inside
    :class:`SessionState`, which round-trips *through* the store, so identity placed there
    becomes data a provider hands back — and a store returning a lineage bearing another
    tenant is a confused deputy with no natural place to be caught. A request is authored
    by the caller and never returned.

    The two session ids must agree. Permitting them to differ would force every provider to
    decide which one to trust, and a provider keying on one while validating the other is
    the same confused-deputy bug arriving by a different route.
    """

    session: SessionReference
    state: SessionState
    required_durability: SnapshotDurability
    expected_revision: str | None = None

    def __post_init__(self) -> None:
        if self.session.session_id != self.state.lineage.session_id:
            raise ValueError(
                "SessionSaveRequest.session names session "
                f"{self.session.session_id!r} but the state's lineage names "
                f"{self.state.lineage.session_id!r}; a save must not be ambiguous "
                "about which session it writes"
            )


@dataclass(frozen=True)
class SessionSaveResult:
    """Committed snapshot and whether a new segment record was created."""

    snapshot: SessionSnapshot
    created: bool


@dataclass(frozen=True)
class TokenPressure:
    """Observed and estimated complete-input pressure for one trigger."""

    trigger: CompactionTrigger
    observed_input_tokens: int | None = None
    estimated_input_tokens: int | None = None


@dataclass(frozen=True)
class CompactionPolicy:
    """Trigger, convergence, tail, circuit-breaker, and strategy bounds."""

    max_context_tokens: int
    trigger_tokens: int
    target_tokens: int
    preserve_recent_tokens: int
    max_consecutive_failures: int = 3
    allow_summarization: bool = True
    allow_offload: bool = True


@dataclass(frozen=True)
class CompactionAssessmentRequest:
    """Authoritative snapshot and pressure inputs for a pure decision."""

    snapshot: SessionSnapshot
    pressure: TokenPressure
    policy: CompactionPolicy
    force: bool = False


@dataclass(frozen=True)
class CompactionAssessment:
    """Revision-bound decision and the count that governed it."""

    snapshot_revision: str
    should_compact: bool
    count_source: TokenCountSource
    evaluated_tokens: int
    trigger_tokens: int
    reason: str


@dataclass(frozen=True)
class CompactionRequest:
    """Authoritative state and policy used to construct a canonical replacement."""

    snapshot: SessionSnapshot
    pressure: TokenPressure
    policy: CompactionPolicy
    force: bool = False
    focus: str | None = None


@dataclass(frozen=True)
class CompactionArtifact:
    """Reloadable content offloaded while canonical history was compacted.

    ``kind`` is this dimension's own vocabulary for *why* the material was offloaded
    -- a transcript, a summary source, a tool payload -- and is deliberately not the
    same axis as ``media_type``, which says how to interpret the bytes once fetched.
    Collapsing the two would force a caller to encode one as the other.

    ``lifetime`` defaults to ``SESSION`` rather than to ``TURN`` as
    ``ToolArtifactReference`` does, because this dimension's contract already promises
    more: ``compact`` states that offloaded material "remains reloadable" and that
    "opaque deletion is not compaction". A compaction artifact that expired with the
    turn would make the replacement history unreloadable, which the contract forbids.
    Defaulting narrower here would not be conservative, it would contradict the
    surrounding obligation.
    """

    artifact_id: str
    kind: str
    locator: str
    source_entry_ids: tuple[str, ...] = ()
    media_type: str = "application/octet-stream"
    lifetime: ArtifactLifetime = ArtifactLifetime.SESSION

    def __post_init__(self) -> None:
        for name in ("artifact_id", "kind", "locator", "media_type"):
            value: object = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"CompactionArtifact.{name} must be a non-empty string"
                )
        lifetime: object = self.lifetime
        if not isinstance(lifetime, ArtifactLifetime):
            raise ValueError(
                "CompactionArtifact.lifetime must be an ArtifactLifetime"
            )
        if not self.lifetime.covers(ArtifactLifetime.SESSION):
            raise ValueError(
                "a compaction artifact must remain reloadable for at least the "
                "session; compact() promises offloaded material stays reloadable"
            )

    def as_reference(self) -> ArtifactReference:
        """Project onto the shared core in :mod:`harness_sdk.common.artifact`."""
        return ArtifactReference(
            artifact_id=self.artifact_id,
            locator=self.locator,
            media_type=self.media_type,
            lifetime=self.lifetime,
        )


@dataclass(frozen=True)
class CompactionResult:
    """Canonical replacement candidate plus transient compaction diagnostics."""

    base_revision: str
    replacement_state: SessionState
    disposition: CompactionDisposition
    strategy: str | None
    tokens_before: int
    tokens_after: int
    removed_entry_ids: tuple[str, ...] = ()
    preserved_tail_entry_ids: tuple[str, ...] = ()
    summary_entry_id: str | None = None
    artifacts: tuple[CompactionArtifact, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class UserMemoryScope:
    """User identity plus optional agent and logical-session visibility scope.

    Reduces to the embedded identity: every member it carried is now an identity member,
    with ``user_id`` mapping to ``principal_id``. Kept as a named record rather than
    replaced by a bare ``ExecutionIdentity`` so each operation's signature still names what
    it scopes, and so a later memory-specific member has somewhere to go.
    """

    identity: ExecutionIdentity

    @property
    def user_id(self) -> str | None:
        return self.identity.principal_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True)
class UserProfileRequest:
    """Scope for stable profile and recent-fact bootstrap."""

    scope: UserMemoryScope


@dataclass(frozen=True)
class UserProfile:
    """Stable summary and ordered recent durable facts."""

    summary: str
    recent_facts: tuple[str, ...] = ()


@dataclass(frozen=True)
class UserProfileResult:
    """Optional durable profile and its source revision."""

    profile: UserProfile | None = None
    revision: str | None = None


@dataclass(frozen=True)
class MemorySearchRequest:
    """Scoped semantic query and optional result bounds."""

    scope: UserMemoryScope
    query: str
    max_results: int | None = None
    minimum_score: float | None = None


@dataclass(frozen=True)
class MemorySearchHit:
    """One ranked durable-memory result with optional retrieval evidence."""

    content: str
    rank: int
    memory_id: str | None = None
    score: float | None = None
    category: str | None = None
    confidence: float | None = None
    durability: str | None = None
    corpus: str | None = None
    locator: str | None = None
    source: str | None = None
    provenance: str | None = None


@dataclass(frozen=True)
class MemorySearchResult:
    """Ordered query-ranked durable-memory hits."""

    hits: tuple[MemorySearchHit, ...] = ()


@dataclass(frozen=True)
class SessionRetentionPolicy:
    """Age, count, and storage bounds for persisted session state."""

    older_than_seconds: int | None = None
    max_sessions: int | None = None
    max_bytes: int | None = None


@dataclass(frozen=True)
class RetentionSweepRequest:
    """Policy plus active and explicitly protected session references."""

    policy: SessionRetentionPolicy
    active_sessions: tuple[SessionReference, ...] = ()
    protected_sessions: tuple[SessionReference, ...] = ()
    now_ms: int | None = None


@dataclass(frozen=True)
class PrunedSession:
    """One removed session segment and the bounds that selected it."""

    lineage: SessionLineage
    causes: tuple[RetentionCause, ...]
    reclaimed_bytes: int | None = None


@dataclass(frozen=True)
class LineageRepair:
    """Parent-link change required after removing an ancestor segment."""

    session_id: str
    segment_id: str
    previous_parent_segment_id: str
    new_parent_segment_id: str | None = None


@dataclass(frozen=True)
class RetentionSweepResult:
    """Ordered removals, lineage repairs, and optional reclaimed storage."""

    removed: tuple[PrunedSession, ...] = ()
    lineage_repairs: tuple[LineageRepair, ...] = ()
    reclaimed_bytes: int | None = None


#: Applicability, widest last. A store may narrow a learning's reach but never widen it,
#: so recall needs a total order to check a ceiling against.
_APPLICABILITY_ORDER: tuple[LearningApplicability, ...] = (
    LearningApplicability.SESSION,
    LearningApplicability.USER,
    LearningApplicability.TENANT,
    LearningApplicability.GLOBAL,
)


@dataclass(frozen=True)
class LearningWriteRequest:
    """Learnings to persist, against one logical session.

    The store does not derive these — ``evaluation_reward.derive_learning`` does. This
    dimension keeps them, which is the only thing that makes a judgement outlive the turn
    that produced it.
    """

    session: SessionReference
    learnings: tuple[Learning, ...]

    def __post_init__(self) -> None:
        if not self.learnings:
            raise ValueError(
                "LearningWriteRequest.learnings must carry at least one learning"
            )


@dataclass(frozen=True)
class LearningWriteResult:
    """What was kept and what was refused.

    Rejection is reported rather than raised: a store that will not keep one learning out
    of five should not fail the other four, and a caller that never learns which was
    dropped will believe all five survived.
    """

    stored_learning_ids: tuple[str, ...] = ()
    rejected_learning_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        overlap = set(self.stored_learning_ids) & set(self.rejected_learning_ids)
        if overlap:
            raise ValueError(
                "LearningWriteResult reports both stored and rejected for: "
                + ", ".join(sorted(overlap))
            )


@dataclass(frozen=True)
class LearningRecallRequest:
    """Ask for learnings applicable to this session, no wider than a stated ceiling.

    ``applicability_ceiling`` is required and has no default. A default would be a
    privacy decision made by the contract on the caller's behalf, and the direction it
    would fail in is serving one tenant's lesson to another.
    """

    session: SessionReference
    applicability_ceiling: LearningApplicability
    limit: int
    query: str | None = None

    def __post_init__(self) -> None:
        limit: object = self.limit
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("LearningRecallRequest.limit must be an integer")
        if limit <= 0:
            raise ValueError("LearningRecallRequest.limit must be greater than zero")
        if self.query is not None and not self.query.strip():
            raise ValueError(
                "LearningRecallRequest.query must be non-empty when supplied"
            )


@dataclass(frozen=True)
class LearningRecallResult:
    """Learnings the store is offering, and the ceiling they were selected under.

    The ceiling is echoed and enforced here rather than trusted: this record is the last
    place a too-wide learning can be caught before a caller puts it in front of a model.
    """

    learnings: tuple[Learning, ...]
    applicability_ceiling: LearningApplicability
    truncated: bool = False

    def __post_init__(self) -> None:
        ceiling = _APPLICABILITY_ORDER.index(self.applicability_ceiling)
        for learning in self.learnings:
            if _APPLICABILITY_ORDER.index(learning.applicability) > ceiling:
                raise ValueError(
                    f"LearningRecallResult returned {learning.learning_id!r} with "
                    f"applicability {learning.applicability.value!r}, wider than the "
                    f"requested ceiling {self.applicability_ceiling.value!r}"
                )
