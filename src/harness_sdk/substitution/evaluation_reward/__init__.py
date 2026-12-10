"""Evaluation and reward — judging without deciding.

This dimension answers "was that good?" and, when asked, "what should be
different next time?" It never answers "should the run continue?" — that
question belongs to ``control_safety``, and a provider that returned,
implied, or encoded a control action would own admission by another name.

A ``Judgement`` is an opinion the caller is free to ignore. Nothing in this
dimension admits, blocks, or halts a turn, and nothing in it persists.
Lessons it derives are ``Learning`` records that a ``memory_management``
provider stores, and neither dimension imports the other: both import
``Learning`` from ``harness_sdk.common.learning``.

Normative contract
------------------

The core operation is ``judge``: given criteria, a target, and a scope, produce
a ``JudgementResult`` that reports disposition first and verdicts second. A
provider outside its competence returns ``DECLINED`` with no verdict; a provider
that looked and cannot tell returns ``INCONCLUSIVE``. Both are honest answers.

Three extensions — ``reward``, ``feedback``, ``learning`` — are independent of
each other and of the core. A harness may implement any combination.

``reward`` converts judgements into a numeric ``RewardSignal`` at a declared
horizon. The signal always cites the judgements it came from. A reward with no
basis is unauditable, so the contract rejects it at construction.

``feedback`` accepts a signal that arrived from outside the judge — a UI
action, an implicit behavioural cue, a conversational correction, or an
external review. The provider converts it into a ``JudgementResult``.

``learning`` turns judgements and feedback into ``Learning`` records a later
turn can act on. The provider derives but does not persist; persistence is
``memory_management``'s ``learnings`` extension. That split is what keeps the
two dimensions from importing each other.

Every result carries ``EvaluatorProvenance`` so that "which evaluator produced
this score" is answerable by construction, not by correlation.

Scale enforcement is structural: a ``Judgement`` whose ``score`` violates its
declared ``ScoreScale`` is rejected at construction. ``BINARY`` admits only the
endpoints; ``UNIT_INTERVAL`` and ``LIKERT_5`` enforce bounds; ``RAW`` is
deliberately unbounded.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
tuples, ``StrEnum`` classifications, and typed exceptions; ``protocol`` carries
the ``@runtime_checkable`` Protocol definitions. This module re-exports both in
full, so every import path
(``harness_sdk.substitution.evaluation_reward.X``) resolves here.

``EvaluationProvider`` is a structural ``Protocol``. Implementations need not
inherit from it, and ``@runtime_checkable`` proves member presence only.

Coroutines, dataclasses, tuples, exceptions, enum and method spellings are
Python choices. Another language may use promises, records, tagged errors, and
ordered collections while preserving the same judgement, disposition, scale,
provenance, and failure rules.
"""

from __future__ import annotations

from harness_sdk.substitution.evaluation_reward.models import (
    CAPABILITY_EVALUATION,
    CriteriaUnsupportedError,
    Criterion,
    EvaluationError,
    EvaluationScope,
    EvaluationTarget,
    EvaluationTargetNotFoundError,
    EvaluatorProvenance,
    FeedbackActor,
    FeedbackChannel,
    FeedbackEvent,
    FeedbackPolarity,
    Judgement,
    JudgementDisposition,
    JudgementMethod,
    JudgementRequest,
    JudgementResult,
    JudgementTimeoutError,
    LearningRequest,
    LearningResult,
    RewardDerivationError,
    RewardHorizon,
    RewardRequest,
    RewardSignal,
    ScoreScale,
    TargetKind,
    Verdict,
    _require_identifier,  # noqa: F401
    _require_in_scale,  # noqa: F401
    _require_text,  # noqa: F401
)
from harness_sdk.substitution.evaluation_reward.protocol import (
    EvaluationFeedbackProvider,
    EvaluationLearningProvider,
    EvaluationProvider,
    EvaluationRewardProvider,
)

__all__ = [
    "CAPABILITY_EVALUATION",
    "CriteriaUnsupportedError",
    "Criterion",
    "EvaluationError",
    "EvaluationFeedbackProvider",
    "EvaluationLearningProvider",
    "EvaluationProvider",
    "EvaluationRewardProvider",
    "EvaluationScope",
    "EvaluationTarget",
    "EvaluationTargetNotFoundError",
    "EvaluatorProvenance",
    "FeedbackActor",
    "FeedbackChannel",
    "FeedbackEvent",
    "FeedbackPolarity",
    "Judgement",
    "JudgementDisposition",
    "JudgementMethod",
    "JudgementRequest",
    "JudgementResult",
    "JudgementTimeoutError",
    "LearningRequest",
    "LearningResult",
    "RewardDerivationError",
    "RewardHorizon",
    "RewardRequest",
    "RewardSignal",
    "ScoreScale",
    "TargetKind",
    "Verdict",
]
