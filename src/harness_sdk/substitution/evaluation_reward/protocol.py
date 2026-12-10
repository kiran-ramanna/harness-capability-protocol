"""Protocol surface for the evaluation-and-reward capability.

See the package docstring (``harness_sdk.substitution.evaluation_reward``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.substitution.evaluation_reward.models import (
    FeedbackEvent,
    JudgementRequest,
    JudgementResult,
    LearningRequest,
    LearningResult,
    RewardRequest,
    RewardSignal,
)


@runtime_checkable
class EvaluationProvider(Protocol):
    """Core: judge a target against criteria and say how far you got.

    ``judge`` alone is the core. A critic that produces no reward, ingests no human
    feedback and derives no learning is a complete and useful implementation.
    The core is what a caller cannot do without, not what any particular
    harness happens to implement.
    """

    async def judge(self, request: JudgementRequest) -> JudgementResult:
        """Judge one target against the supplied criteria, and say how far you got.

        The returned ``JudgementResult`` reports a disposition first and a verdict
        second: a provider asked to judge something outside its competence returns
        ``DECLINED`` with a reason rather than inventing a ``FAIL``. A provider that
        looked and cannot tell returns a judgement whose verdict is ``INCONCLUSIVE``;
        that is a judgement, not a decline.

        The provider must not return, imply, or encode a control action. Saying the goal
        was not satisfied is this dimension's job; deciding the run therefore stops is
        ``control_safety``'s.

        Raises ``CriteriaUnsupportedError`` when this evaluator does not judge the
        requested criteria, ``JudgementTimeoutError`` when ``deadline_ms`` is
        exceeded, and ``EvaluationTargetNotFoundError`` when the referenced
        episode or observation is not available to it.
        """
        ...


@runtime_checkable
class EvaluationRewardProvider(EvaluationProvider, Protocol):
    """Extension ``reward``: convert judgements into numbers a training consumer can use.

    An extension because a harness may judge without ever training, and reward
    derivation may occur outside the serving process entirely.
    """

    async def derive_reward(self, request: RewardRequest) -> RewardSignal:
        """Convert the named judgements into a reward signal at the requested horizon.

        The returned signal cites the judgements it came from and declares the scale
        its value is read on. The provider must honour ``request.horizon`` rather than
        substituting its own: the caller is doing credit assignment and cannot recover
        the horizon from the number.

        The provider must not invent a reward for a judgement it was not given, and must
        not emit a signal for a declined outcome — there is no judgement behind it.

        Raises ``RewardDerivationError`` when no reward can be derived from the
        supplied judgements, including when one of them cannot be resolved.
        """
        ...


@runtime_checkable
class EvaluationFeedbackProvider(EvaluationProvider, Protocol):
    """Extension ``feedback``: accept a signal that arrived from outside the judge.

    An extension rather than core because many harnesses have no
    feedback intake at all, and a contract requiring it would be one they could not
    satisfy.
    """

    async def record_feedback(self, event: FeedbackEvent) -> JudgementResult:
        """Accept one feedback event and return the resulting judgement.

        The provider converts a feedback signal into a judgement result: the feedback is
        evidence; the returned ``JudgementResult`` is the conclusion drawn from it.

        Raises ``EvaluationTargetNotFoundError`` when the target the feedback names
        is not available to this evaluator.
        """
        ...


@runtime_checkable
class EvaluationLearningProvider(EvaluationProvider, Protocol):
    """Extension ``learning``: turn judgements and feedback into reusable lessons.

    An extension because a critic that scores and never feeds anything back is a complete
    implementation. The distinguishing act of learning is that a judgement changes a later
    turn, and a provider that does not do that is still a legitimate evaluator.
    """

    async def derive_learning(
        self,
        request: LearningRequest,
    ) -> LearningResult:
        """Turn judgements and feedback into lessons a later turn can act on.

        Returns a ``LearningResult`` containing one or more learnings. Every
        returned learning must cite only judgements or feedback the request supplied — a
        provider may not attribute a lesson to evidence the caller never mentioned.

        The provider does not persist anything. Persistence is
        ``memory_management``'s ``learnings`` extension, and a provider that wrote to a
        store here would be two dimensions at once.

        Raises ``EvaluationError`` when evidence was supplied but could not be
        read at all. Deriving nothing is not an error.
        """
        ...
