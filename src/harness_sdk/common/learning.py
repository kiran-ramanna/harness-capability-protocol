"""``Learning`` — one lesson, derived by evaluation and kept by memory.

Evaluation is the only dimension that can say a turn went badly and why. Memory is the
only dimension that can carry that across turns. Neither may import the other (no
dimension imports another), so the record they exchange is promoted here — the move
``HarnessReference`` already made in ``resolution.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from harness_sdk.common.identity import ExecutionIdentity


def _require_identifier(value: object, name: str) -> None:
    """Identifiers and statements are non-empty. Shape is not inspected."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


class LearningApplicability(StrEnum):
    """The widest population a learning may be applied to.

    This is a bound, not a routing instruction: a store may apply a ``TENANT`` learning
    to one session within that tenant, but never outside it. It exists because a lesson
    derived from one user's correction is a privacy incident if it reaches another
    tenant, and that is not a judgement the store can make on its own.
    """

    SESSION = "session"
    USER = "user"
    TENANT = "tenant"
    GLOBAL = "global"


class LearningRetention(StrEnum):
    """How long a learning is expected to survive.

    ``EPHEMERAL`` learnings are correct only while the session that produced them is
    live — a chosen file path, a disambiguated referent. ``DURABLE`` learnings outlive
    it. The producer declares which, because the store cannot tell them apart.
    """

    EPHEMERAL = "ephemeral"
    DURABLE = "durable"


@dataclass(frozen=True, slots=True)
class Learning:
    """One lesson, in a form a later turn can act on.

    A learning is a *statement*, not a score. A score answers "how did that go"; a
    statement answers "what should be different next time", and only the second is
    something ``context_assembly`` can put in front of a model.
    """

    #: Identity is embedded rather than restated.
    identity: ExecutionIdentity

    #: Opaque, assigned by the producer, stable for the life of the learning.
    learning_id: str

    #: The lesson, in the natural language a later turn will be shown.
    statement: str

    #: The widest population this may be applied to. A bound, not a routing hint.
    applicability: LearningApplicability

    #: Whether the lesson outlives the session that produced it.
    retention: LearningRetention

    #: Judgement **and feedback** ids this was derived from. At least one — a learning
    #: with no evidence behind it is an assertion, and this dimension does not traffic
    #: in those. Feedback ids belong here because the design permits a lesson derived
    #: from feedback alone, with no judgement at all; a judgements-only field would be
    #: empty in exactly that case and the non-empty rule would be unsatisfiable.
    evidence: tuple[str, ...]

    #: Producer's confidence in the lesson, in ``[0.0, 1.0]``. A consumer may threshold
    #: on it; nothing here says where the threshold goes.
    confidence: float

    def __post_init__(self) -> None:
        _require_identifier(self.learning_id, "Learning.learning_id")
        _require_identifier(self.statement, "Learning.statement")
        if not self.evidence:
            raise ValueError(
                "Learning.evidence must name at least one judgement or feedback event"
            )
        for evidence_id in self.evidence:
            _require_identifier(
                evidence_id, "Learning.evidence entry"
            )
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("Learning.confidence must be within [0.0, 1.0]")


__all__ = ["Learning", "LearningApplicability", "LearningRetention"]
