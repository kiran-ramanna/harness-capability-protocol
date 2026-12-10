"""Data models for the evaluation-and-reward capability.

See the package docstring (``harness_sdk.substitution.evaluation_reward``)
for the normative contract. This module holds the capability constant, validators,
closed classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.learning import Learning
from harness_sdk.common.resolution import HarnessReference

CAPABILITY_EVALUATION = "evaluation"


# ---------------------------------------------------------------------------
# Module-private validators
# ---------------------------------------------------------------------------


def _require_identifier(value: object, name: str) -> None:
    """Identifiers are non-empty and opaque.  Shape is not inspected."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_text(value: object, name: str) -> None:
    """Free text is non-empty."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty")


# ---------------------------------------------------------------------------
# Classifications — nine StrEnum
# ---------------------------------------------------------------------------


class Verdict(StrEnum):
    """The outcome of one judgement.

    ``INCONCLUSIVE`` is not a failure — it is the honest answer when the evidence does
    not support a verdict, and it exists so that a provider is never forced to invent a
    ``FAIL`` it cannot defend.  A caller that treats ``INCONCLUSIVE`` as ``FAIL`` has
    made a policy choice; the contract does not make it for them.
    """

    PASS = "pass"
    FAIL = "fail"
    PARTIAL = "partial"
    INCONCLUSIVE = "inconclusive"


class ScoreScale(StrEnum):
    """How a score is to be read.

    A bare number is uninterpretable across providers: 3 is excellent on a Likert scale
    and near-worthless on a unit interval.  The scale travels with the score so that no
    consumer has to know which provider produced it.
    """

    BINARY = "binary"
    UNIT_INTERVAL = "unit_interval"
    LIKERT_5 = "likert_5"
    RAW = "raw"


class TargetKind(StrEnum):
    """What is being judged.

    A turn and an episode are judged with different evidence and are not comparable, so
    the kind is on the target rather than inferred from the id.  ``TRAJECTORY`` is the
    ordered sequence of steps; ``EPISODE`` is the bounded unit of work containing it.
    """

    TURN = "turn"
    EPISODE = "episode"
    TRAJECTORY = "trajectory"
    ARTIFACT = "artifact"
    TOOL_CALL = "tool_call"


class JudgementMethod(StrEnum):
    """What produced the judgement.

    Kept because it changes what the judgement is worth: a ``HUMAN`` verdict and a
    ``MODEL`` verdict on the same target are not interchangeable evidence, and a consumer
    building a training set needs to be able to tell them apart.
    """

    MODEL = "model"
    HEURISTIC = "heuristic"
    HUMAN = "human"
    PROGRAMMATIC = "programmatic"


class JudgementDisposition(StrEnum):
    """How far the provider got.

    Distinct from ``Verdict``.  ``DECLINED`` with no verdict is a provider saying "not my
    competence"; ``INCONCLUSIVE`` is a provider saying "I looked and cannot tell".  A
    provider that returns ``DECLINED`` must not also return a verdict.
    """

    COMPLETE = "complete"
    PARTIAL = "partial"
    DECLINED = "declined"


class RewardHorizon(StrEnum):
    """When a reward signal applies.

    ``IMMEDIATE`` attaches to the step that earned it, ``TERMINAL`` to the end of the
    episode, ``DISCOUNTED`` to a span whose credit decays backwards.  The horizon is
    declared rather than inferred because the consumer assigning credit cannot recover it
    from the number alone.
    """

    IMMEDIATE = "immediate"
    TERMINAL = "terminal"
    DISCOUNTED = "discounted"


class FeedbackChannel(StrEnum):
    """Where a feedback signal arrived from.

    ``EXPLICIT_UI`` is a thumb; ``IMPLICIT_SIGNAL`` is a copy, a retry, or an
    abandonment; ``CONVERSATIONAL`` is a correction said in the turn itself;
    ``EXTERNAL_REVIEW`` is an out-of-band rater.  They differ in how much they can be
    trusted, which is a consumer's decision to make and therefore a fact the contract
    must carry.
    """

    EXPLICIT_UI = "explicit_ui"
    IMPLICIT_SIGNAL = "implicit_signal"
    CONVERSATIONAL = "conversational"
    EXTERNAL_REVIEW = "external_review"


class FeedbackPolarity(StrEnum):
    """The direction of a feedback signal."""

    POSITIVE = "positive"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"


class FeedbackActor(StrEnum):
    """Who or what produced a feedback signal.

    Separate from :class:`FeedbackChannel`: a reviewer may use the same UI control as an
    end user, and the two signals are not worth the same.
    """

    END_USER = "end_user"
    REVIEWER = "reviewer"
    AUTOMATED = "automated"


# ---------------------------------------------------------------------------
# Scale enforcement
# ---------------------------------------------------------------------------

_SCALE_BOUNDS: dict[ScoreScale, tuple[float, float]] = {
    ScoreScale.BINARY: (0.0, 1.0),
    ScoreScale.UNIT_INTERVAL: (0.0, 1.0),
    ScoreScale.LIKERT_5: (1.0, 5.0),
}


def _require_in_scale(value: object, scale: ScoreScale, name: str) -> None:
    """A number is meaningless without the scale it is read on, so check it against one.

    ``BINARY`` additionally admits only the endpoints: a 0.5 on a binary scale is a
    provider that has confused confidence with outcome, and that is worth failing loudly
    rather than passing on to a consumer that will average it.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name} must be a real number")
    bounds = _SCALE_BOUNDS.get(scale)
    if bounds is None:
        return
    low, high = bounds
    if not low <= value <= high:
        raise ValueError(
            f"{name} must be within [{low}, {high}] on scale {scale.value}"
        )
    if scale is ScoreScale.BINARY and value not in (0.0, 1.0):
        raise ValueError(
            f"{name} on a binary scale must be exactly 0.0 or 1.0"
        )


# ---------------------------------------------------------------------------
# Failure hierarchy — five types
# ---------------------------------------------------------------------------


class EvaluationError(Exception):
    """Base error for the evaluation and reward dimension."""


class EvaluationTargetNotFoundError(EvaluationError):
    """The referenced episode or observation is not available to the evaluator.

    Fault: the host or the configuration — it asked the evaluator to judge
    something it cannot see.
    """


class CriteriaUnsupportedError(EvaluationError):
    """The evaluator does not judge the requested criteria.

    Preferred at resolution time when the provider's supported criteria are
    known statically; required at call time for dynamically supplied criteria
    the provider has never seen.

    Fault: the configuration — it bound criteria to an evaluator that does not
    support them.
    """


class JudgementTimeoutError(EvaluationError):
    """``deadline_ms`` exceeded before the provider could produce a judgement.

    Fault: the plugin (it was too slow) or the configuration (the deadline was
    too tight).
    """


class RewardDerivationError(EvaluationError):
    """A reward cannot be derived from the supplied judgements.

    Fault: the plugin (its derivation logic failed) or the host (it supplied
    judgements that do not support reward derivation).
    """


# ---------------------------------------------------------------------------
# Module-private optional-identifier helper
# ---------------------------------------------------------------------------


def _require_optional_identifier(value: str | None, name: str) -> None:
    """Optional identifiers are either absent or non-empty."""
    if value is not None:
        _require_identifier(value, name)


# ---------------------------------------------------------------------------
# Data records — twelve
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EvaluationScope:
    """Whose work is being judged.

    Identity is embedded rather than restated. Read-only properties delegate to
    the embedded ``ExecutionIdentity`` so that callers can name ``scope.session_id``
    without knowing the embedding structure.
    """

    identity: ExecutionIdentity

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def turn_id(self) -> str | None:
        return self.identity.turn_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True, slots=True)
class EvaluationTarget:
    """The thing being judged, named by kind and opaque ids.

    The kind is carried rather than inferred from the ids: a turn and an artifact are
    judged on different evidence and their scores are not comparable, and no consumer
    should have to parse an identifier to find that out. Ids only, never content.
    """

    kind: TargetKind
    episode_id: str | None = None
    observation_ids: tuple[str, ...] = ()
    turn_id: str | None = None

    def __post_init__(self) -> None:
        _require_optional_identifier(self.episode_id, "EvaluationTarget.episode_id")
        _require_optional_identifier(self.turn_id, "EvaluationTarget.turn_id")
        for obs_id in self.observation_ids:
            _require_identifier(obs_id, "EvaluationTarget.observation_ids entry")
        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError(
                "EvaluationTarget.observation_ids must not contain duplicates"
            )


@dataclass(frozen=True, slots=True)
class Criterion:
    """One thing a judge asks about, and the scale its answer is read on."""

    criterion_id: str
    description: str
    scale: ScoreScale
    weight: float | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.criterion_id, "Criterion.criterion_id")
        _require_identifier(self.description, "Criterion.description")
        if self.weight is not None:
            weight: object = self.weight
            if not isinstance(weight, (int, float)) or weight <= 0:
                raise ValueError("Criterion.weight must be greater than zero")


@dataclass(frozen=True, slots=True)
class Judgement:
    """One completed judgement of one criterion on one target.

    ``score`` is optional because some verdicts (``PASS`` / ``FAIL``) are categorical
    and a forced number would be read as quantitative confidence it does not represent.
    When present, the score is validated against its scale.
    """

    judgement_id: str
    criterion_id: str
    verdict: Verdict
    score: float | None = None
    scale: ScoreScale = ScoreScale.RAW
    rationale: str | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.judgement_id, "Judgement.judgement_id")
        _require_identifier(self.criterion_id, "Judgement.criterion_id")
        if self.score is not None:
            _require_in_scale(self.score, self.scale, "Judgement.score")
        if self.rationale is not None:
            _require_identifier(self.rationale, "Judgement.rationale")
        if self.confidence is not None:
            if not 0.0 <= self.confidence <= 1.0:
                raise ValueError(
                    "Judgement.confidence must be within [0.0, 1.0]"
                )


@dataclass(frozen=True, slots=True)
class EvaluatorProvenance:
    """Which evaluator produced a result, and how.

    Every judgement is attributable (normative rule 4). ``harness`` is imported from
    ``harness_sdk/common/resolution.py:HarnessReference``.
    """

    harness: HarnessReference
    evaluator_id: str
    method: JudgementMethod
    model: str | None
    contract_version: str

    def __post_init__(self) -> None:
        _require_identifier(self.evaluator_id, "EvaluatorProvenance.evaluator_id")
        _require_identifier(
            self.contract_version, "EvaluatorProvenance.contract_version"
        )
        _require_optional_identifier(self.model, "EvaluatorProvenance.model")


@dataclass(frozen=True, slots=True)
class JudgementRequest:
    """Everything a provider needs to judge one target once.

    ``criteria`` must be non-empty and carry unique ``criterion_id`` values — "judge this
    against nothing" is a caller error, not an inconclusive verdict. ``rubric_id`` is an
    opaque reference: rubrics, datasets and aggregation stay outside this dimension.
    """

    scope: EvaluationScope
    target: EvaluationTarget
    criteria: tuple[Criterion, ...]
    rubric_id: str | None = None
    deadline_ms: int | None = None

    def __post_init__(self) -> None:
        if not self.criteria:
            raise ValueError(
                "JudgementRequest.criteria must name at least one criterion"
            )
        seen: set[str] = set()
        for criterion in self.criteria:
            if criterion.criterion_id in seen:
                raise ValueError(
                    f"JudgementRequest.criteria repeats criterion "
                    f"{criterion.criterion_id!r}"
                )
            seen.add(criterion.criterion_id)
        _require_optional_identifier(self.rubric_id, "JudgementRequest.rubric_id")
        if self.deadline_ms is not None and self.deadline_ms <= 0:
            raise ValueError("JudgementRequest.deadline_ms must be positive")


@dataclass(frozen=True, slots=True)
class JudgementResult:
    """How far the provider got, and the judgements it produced.

    Separating disposition from verdict is what lets a provider decline without lying. A
    provider outside its competence returns ``DECLINED`` with empty judgements; it does
    not invent a ``FAIL``, and it does not raise, because being asked the wrong question
    is not an error. Non-declined dispositions require at least one judgement.
    """

    judgements: tuple[Judgement, ...]
    target: EvaluationTarget
    evaluator: EvaluatorProvenance
    disposition: JudgementDisposition

    def __post_init__(self) -> None:
        if self.disposition is not JudgementDisposition.DECLINED:
            if not self.judgements:
                raise ValueError(
                    f"JudgementResult.{self.disposition.value} must carry "
                    f"at least one judgement"
                )
        seen: set[str] = set()
        for judgement in self.judgements:
            if judgement.judgement_id in seen:
                raise ValueError(
                    f"JudgementResult.judgements repeats "
                    f"{judgement.judgement_id!r}"
                )
            seen.add(judgement.judgement_id)


@dataclass(frozen=True, slots=True)
class RewardRequest:
    """Ask a provider to turn judgements into a numeric training signal.

    The horizon is on the request as well as on the resulting signal: the caller decides
    what credit assignment it needs, and a provider that silently substituted a different
    horizon would produce a number the caller would misread.
    """

    scope: EvaluationScope
    judgements: tuple[Judgement, ...]
    horizon: RewardHorizon

    def __post_init__(self) -> None:
        if not self.judgements:
            raise ValueError(
                "RewardRequest.judgements must name at least one judgement"
            )
        seen: set[str] = set()
        for judgement in self.judgements:
            if judgement.judgement_id in seen:
                raise ValueError(
                    f"RewardRequest.judgements repeats "
                    f"{judgement.judgement_id!r}"
                )
            seen.add(judgement.judgement_id)


@dataclass(frozen=True, slots=True)
class RewardSignal:
    """A judgement converted into a number a training consumer can use.

    Always derived: ``basis`` may not be empty. A reward with nothing behind it is a
    number a consumer cannot audit, and this dimension does not emit one.
    """

    signal_id: str
    value: float
    scale: ScoreScale
    horizon: RewardHorizon
    basis: tuple[str, ...]
    provenance: EvaluatorProvenance

    def __post_init__(self) -> None:
        _require_identifier(self.signal_id, "RewardSignal.signal_id")
        _require_in_scale(self.value, self.scale, "RewardSignal.value")
        if not self.basis:
            raise ValueError(
                "RewardSignal.basis must name at least one judgement"
            )
        seen: set[str] = set()
        for judgement_id in self.basis:
            _require_identifier(judgement_id, "RewardSignal.basis entry")
            if judgement_id in seen:
                raise ValueError(
                    f"RewardSignal.basis repeats {judgement_id!r}"
                )
            seen.add(judgement_id)


@dataclass(frozen=True, slots=True)
class FeedbackEvent:
    """A signal that arrived from outside the judge.

    Channel, polarity and actor are three axes rather than one enum because they vary
    independently: a reviewer and an end user may press the same button, and the two
    signals are not worth the same to a consumer.
    """

    feedback_id: str
    scope: EvaluationScope
    target: EvaluationTarget
    channel: FeedbackChannel
    polarity: FeedbackPolarity
    actor: FeedbackActor
    comment: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.feedback_id, "FeedbackEvent.feedback_id")
        if self.comment is not None:
            _require_identifier(self.comment, "FeedbackEvent.comment")


@dataclass(frozen=True, slots=True)
class LearningRequest:
    """Ask a provider to turn judgements and feedback into lessons.

    Either source alone is enough: a contract that required a judgement would have
    nothing to say about a feedback-only learning derivation.
    """

    scope: EvaluationScope
    judgements: tuple[Judgement, ...] = ()
    feedback: tuple[FeedbackEvent, ...] = ()

    def __post_init__(self) -> None:
        if not self.judgements and not self.feedback:
            raise ValueError(
                "LearningRequest must supply judgements, feedback, or both"
            )
        seen_j: set[str] = set()
        for judgement in self.judgements:
            if judgement.judgement_id in seen_j:
                raise ValueError(
                    f"LearningRequest.judgements repeats "
                    f"{judgement.judgement_id!r}"
                )
            seen_j.add(judgement.judgement_id)
        seen_f: set[str] = set()
        for fb in self.feedback:
            if fb.feedback_id in seen_f:
                raise ValueError(
                    f"LearningRequest.feedback repeats "
                    f"{fb.feedback_id!r}"
                )
            seen_f.add(fb.feedback_id)


@dataclass(frozen=True, slots=True)
class LearningResult:
    """The lessons a provider derived, and who derived them.

    ``learnings`` may be empty; an empty tuple is a successful answer meaning the
    evidence supported no defensible lesson — it is not a failure and not an error.
    When non-empty, ``learning_id`` values must be unique.
    """

    learnings: tuple[Learning, ...]
    provenance: EvaluatorProvenance

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for learning in self.learnings:
            if learning.learning_id in seen:
                raise ValueError(
                    f"LearningResult.learnings repeats "
                    f"{learning.learning_id!r}"
                )
            seen.add(learning.learning_id)
