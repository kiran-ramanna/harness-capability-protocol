"""Protocol surface for the training-bridge capability.

See the package docstring (``harness_sdk.substitution.training_bridge``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from harness_sdk.substitution.training_bridge.models import (
    AnnotationReceipt,
    AnnotationWriteRequest,
    EpisodeHandle,
    EpisodeOpenRequest,
    EpisodeSealReceipt,
    EpisodeSealRequest,
    EventReceipt,
    EventWriteRequest,
    TrainingExportRequest,
    TrainingRecord,
)


@runtime_checkable
class TrainingBridgeProvider(Protocol):
    """Core training-bridge contract: the durable episode lifecycle.

    The episode lifecycle — open, record, seal — is indivisible, because a half-open
    episode is not trainable data. An implementation that can open and append but never
    seal produces nothing a dataset can consume, so the three operations are one core
    rather than a core and two extensions.

    Annotation and export consume *sealed* episodes and may live elsewhere entirely — a
    harness may capture episodes while an external grader annotates them and an offline job
    exports them. Each is therefore declared as its own extension below.
    """

    async def open_episode(
        self,
        request: EpisodeOpenRequest,
    ) -> EpisodeHandle:
        """Create or recover one authorized durable versioned episode.

        Repeating the same idempotency key and descriptor returns the same
        logical handle; reusing the key with different content is a conflict.
        Denied capture raises ``CaptureNotAuthorizedError`` before content is
        stored.

        Opening precedes capture so authorization, policy, schema identity,
        and episode ownership are fixed before the first event is accepted.
        """
        ...

    async def record_event(
        self,
        request: EventWriteRequest,
    ) -> EventReceipt:
        """Atomically append one typed event at the expected sequence.

        The receipt proves durable placement. A retry with the same key and
        content returns the same sequence; gaps, forks, changed retries, and
        appends after seal raise typed state errors.

        Durable receipts make retries and sequence validation observable.
        Best-effort callbacks or diagnostic snapshots do not satisfy this
        operation.
        """
        ...

    async def seal_episode(
        self,
        request: EpisodeSealRequest,
    ) -> EpisodeSealReceipt:
        """Seal the immutable sequence with outcome and aggregate usage.

        The expected last sequence prevents a terminal record from racing an
        append. Repeating an identical seal is idempotent; a different outcome
        raises ``SealConflictError``.

        Sealing binds terminal facts to the final sequence and makes
        completion consumable without relying on separate runtime state.
        """
        ...


@runtime_checkable
class TrainingAnnotationsProvider(TrainingBridgeProvider, Protocol):
    """Extension ``annotations``: carry externally computed judgements on sealed episodes.

    Separable from capture by construction. Annotation consumes a sealed episode, and the
    value it stores is computed outside this provider — by an external grader, preference
    builder, or reward function — so a harness that captures episodes and stores no
    judgement at all is a complete implementation of the core.
    """

    async def write_annotations(
        self,
        request: AnnotationWriteRequest,
    ) -> AnnotationReceipt:
        """Attach an externally computed revisioned overlay after seal.

        This operation accepts scores, rewards, preferences, labels, and
        critiques with provenance. It does not execute a judge, calculate a
        reward, or mutate the episode event sequence.

        Keeping judgement computation external prevents capture from owning
        evaluation. This operation is strictly a governed storage boundary.
        """
        ...


@runtime_checkable
class TrainingExportProvider(TrainingBridgeProvider, Protocol):
    """Extension ``export``: project sealed episodes into a dataset-facing view.

    Independent of annotation — a harness may export unannotated episodes, or store
    annotations that a different system exports. Export reads sealed episodes only, so it
    may live in an offline job rather than in the capturing process.
    """

    def export_training_records(
        self,
        request: TrainingExportRequest,
    ) -> AsyncIterator[TrainingRecord]:
        """Stream a bounded purpose-checked episode or model-sample projection.

        Export preserves event order, request/outcome correlation, terminal
        state, the requested annotation revision, schema identity, and
        warnings. It rejects unauthorized purpose and expired retention.
        Serialization and dataset transport remain implementation choices.

        A training export is a governed, versioned projection, not an
        operational diagnostic snapshot or implementation-specific file dump.
        """
        ...
