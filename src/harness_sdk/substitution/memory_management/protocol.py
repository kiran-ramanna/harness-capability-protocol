"""Protocol surface for the memory-management capability.

See the package docstring (``harness_sdk.substitution.memory_management``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Final, Protocol, runtime_checkable

from harness_sdk.common.resolution import InterfaceVersion
from harness_sdk.substitution.memory_management.models import (
    CompactionAssessment,
    CompactionAssessmentRequest,
    CompactionRequest,
    CompactionResult,
    LearningRecallRequest,
    LearningRecallResult,
    LearningWriteRequest,
    LearningWriteResult,
    MemorySearchRequest,
    MemorySearchResult,
    RetentionSweepRequest,
    RetentionSweepResult,
    SessionLoadRequest,
    SessionLoadResult,
    SessionSaveRequest,
    SessionSaveResult,
    UserProfileRequest,
    UserProfileResult,
)

#: The version of *this dimension's contract* -- the Protocols below and the models they
#: carry. Published here so that an implementation reports a number it was compiled
#: against rather than one its consumer invented on its behalf.
#:
#: That distinction is the whole reason this constant exists. Before it, every descriptor
#: in every harness wrote ``InterfaceVersion(major=1, minor=0)`` as a literal. For an
#: in-process provider that is merely redundant. For a provider behind a socket it is
#: unsound: the harness fabricates the remote's version locally, so
#: :meth:`~harness_sdk.common.resolution.InterfaceVersion.is_compatible_with` compares the
#: harness to itself and cannot fail. A service built against an older contract would be
#: registered as current and diagnosed at call time, if at all.
#:
#: **Why 1.0 and not 2.0**, given that requiring a session reference on
#: :class:`~...models.SessionSaveRequest` was a breaking change to the save shape: 1.0 is
#: the number every existing implementation already declares by literal, and the break
#: landed inside the same unreleased window in which this constant is first published.
#: Announcing 2.0 would claim a 1.0 that no consumer ever held. The package is pre-1.0 and
#: its README already withholds the deprecation guarantee until then. **The next breaking
#: change to these Protocols or models bumps the major**, and from that point the number is
#: load-bearing.
CONTRACT_VERSION: Final = InterfaceVersion(major=1, minor=0)


@runtime_checkable
class MemoryManagementProvider(Protocol):
    """Core memory contract: durable session state, loaded and committed.

    Load and save *are* the dimension — an implementation without them serves nothing.
    Compaction, recall and retention are three independent capabilities a harness may
    provide in any combination, each declared as its own extension below.

    Extensions are advertised only when every operation in that extension is
    implemented. The core remains useful without compaction, recall, or retention.
    """

    async def load_session(
        self,
        request: SessionLoadRequest,
    ) -> SessionLoadResult:
        """Load one fresh atomic continuation snapshot or report absence.

        History, continuation payload, compaction state, lineage, revision, and
        durability come from one commit. Corrupt state raises
        ``SessionStateError`` rather than becoming an empty session.

        The provider obtains every field from one coherent revision; combining
        independent reads into an apparently atomic snapshot is non-conformant.
        """
        ...

    async def save_session(
        self,
        request: SessionSaveRequest,
    ) -> SessionSaveResult:
        """Atomically commit canonical continuation state at the requested tier.

        A stale expected revision raises ``SessionConflictError``. Failure to
        achieve the requested durability raises ``SessionPersistenceError``;
        transient success may not be reported as durable success.

        The commit boundary covers history and continuation metadata together.
        Partial writes may not be reported as a successful snapshot.
        """
        ...

@runtime_checkable
class MemoryCompactionProvider(MemoryManagementProvider, Protocol):
    """Extension ``compaction``: relieve token pressure without losing continuity.

    Paired deliberately. Assessing pressure without being able to act on it is a metric,
    not a capability, so a descriptor claiming only one of the two is treated as not
    providing the extension at all.
    """

    def assess_compaction(
        self,
        request: CompactionAssessmentRequest,
    ) -> CompactionAssessment:
        """Return a revision-bound pressure decision without changing state.

        Observed input usage takes precedence over an estimate. Reactive
        context rejection and explicit force may bypass the ordinary trigger
        and proactive failure circuit breaker.

        The decision is advisory and revision-bound; it does not reserve or
        mutate memory state.
        """
        ...

    async def compact(
        self,
        request: CompactionRequest,
    ) -> CompactionResult:
        """Return a valid canonical replacement candidate, not a request view.

        The replacement preserves logical continuity, a valid recent tail,
        complete tool-call/result structure, active work, and reloadable
        offload references. It becomes durable only after ``save_session``.

        Offloaded material remains reloadable and lineage-preserving; opaque
        deletion is not compaction.
        """
        ...

@runtime_checkable
class MemoryRecallProvider(MemoryManagementProvider, Protocol):
    """Extension ``recall``: durable user memory beyond the current session.

    Independent of compaction — a harness may summarise history without any durable user
    profile, or hold a profile without ever compacting.
    """

    async def load_user_profile(
        self,
        request: UserProfileRequest,
    ) -> UserProfileResult:
        """Load stable user summary and ordered recent facts.

        No stored profile is a successful empty result. Backend failure raises
        ``RecallError`` rather than returning an indistinguishable empty value.

        Source and freshness information must remain sufficient to distinguish
        the stable summary from recent facts.
        """
        ...

    async def search_memory(
        self,
        request: MemorySearchRequest,
    ) -> MemorySearchResult:
        """Return ordered user-scoped recall with available retrieval evidence.

        A supplied logical session constrains visibility. Implementations
        preserve identifiers, similarity, category, confidence, and durability
        metadata when available. An adapter must reject an unsupported stronger
        scope rather than silently ignoring it.
        """
        ...

@runtime_checkable
class MemoryRetentionProvider(MemoryManagementProvider, Protocol):
    """Extension ``retention``: enforce declared bounds on persisted session state.

    Retention is optional because bounded cleanup may be delegated to storage policy.
    Providers that advertise this extension must preserve semantic protections and repair
    surviving lineage.
    """

    async def prune_sessions(
        self,
        request: RetentionSweepRequest,
    ) -> RetentionSweepResult:
        """Enforce session retention without deleting protected continuity.

        Every removal and parent-link repair is reported. Shared artifacts are
        deleted only after their final surviving reference disappears.

        Retention is semantic memory policy, not idle-client or cache-entry
        maintenance.
        """
        ...


@runtime_checkable
class MemoryLearningsProvider(MemoryManagementProvider, Protocol):
    """Extension ``learnings``: keep and return the lessons evaluation derives.

    An extension, not core, for the same reason ``retention`` is: no reference harness has
    a general learning store, so a contract requiring one would be unsatisfiable today.
    It is the seam that closes the evaluation loop — without it a judgement is an
    observation, and the next turn repeats the mistake.
    """

    async def persist_learning(
        self,
        request: LearningWriteRequest,
    ) -> LearningWriteResult:
        """Keep the supplied learnings, reporting any the store refused.

        The provider must not widen a learning's ``applicability`` and must not alter its
        ``statement``. It may refuse one — reporting it in ``rejected_learning_ids`` — but
        it may not silently keep an edited version, because the caller would then believe
        a lesson it never wrote is in the store.

        ``EPHEMERAL`` learnings may be dropped when their session ends; ``DURABLE`` ones
        may not be dropped by this operation at all.

        Raises ``SessionPersistenceError`` when nothing could be persisted. The
        ``learnings`` extension adds no failure type of its own.
        """
        ...

    async def recall_learnings(
        self,
        request: LearningRecallRequest,
    ) -> LearningRecallResult:
        """Return learnings applicable to the session, no wider than the stated ceiling.

        The ceiling is a hard bound, not a preference: returning a ``GLOBAL`` learning to
        a caller that asked for ``SESSION`` is how one tenant's data reaches another, and
        ``LearningRecallResult`` rejects it at construction rather than trusting the
        provider.

        At most ``request.limit`` learnings are returned; if more were available the
        result says ``truncated``. Ordering is the provider's to choose and is not
        specified — a caller that needs a particular order must sort.

        Raises ``RecallError`` when recall could not be performed. An empty result
        is successful recall, not a failed one.
        """
        ...
