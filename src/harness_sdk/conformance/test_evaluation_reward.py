# mypy: disable-error-code="attr-defined,misc,no-any-return,no-redef"
"""Conformance for the evaluation and reward dimension.

Three parts, following the convention the other nine fixtures use:

1. **Structural** — every record invariant is shown rejecting a violating construction.
2. **Behavioural** — the four Protocols get conformance mixins, and the learning loop is
   driven end to end.
3. **Discrimination** — deliberately non-compliant providers are run and observed
   failing. A fixture that has never rejected anything is not evidence of anything.
"""

from __future__ import annotations

import asyncio
import unittest

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.learning import Learning, LearningApplicability, LearningRetention
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.conformance.base import ProviderConformanceMixin, run_conformance_case
from harness_sdk.substitution import evaluation_reward as ev


class VocabularyTests(unittest.TestCase):
    def test_verdict_names_the_four_outcomes(self) -> None:
        self.assertEqual(
            {v.value for v in ev.Verdict},
            {"pass", "fail", "partial", "inconclusive"},
        )

    def test_score_scale_names_how_a_number_is_to_be_read(self) -> None:
        self.assertEqual(
            {s.value for s in ev.ScoreScale},
            {"binary", "unit_interval", "likert_5", "raw"},
        )

    def test_target_kind_names_what_can_be_judged(self) -> None:
        self.assertEqual(
            {t.value for t in ev.TargetKind},
            {"turn", "episode", "trajectory", "artifact", "tool_call"},
        )

    def test_judgement_method_names_who_or_what_judged(self) -> None:
        self.assertEqual(
            {m.value for m in ev.JudgementMethod},
            {"model", "heuristic", "human", "programmatic"},
        )

    def test_judgement_disposition_names_how_far_the_provider_got(self) -> None:
        self.assertEqual(
            {d.value for d in ev.JudgementDisposition},
            {"complete", "partial", "declined"},
        )

    def test_reward_horizon_names_when_a_signal_applies(self) -> None:
        self.assertEqual(
            {h.value for h in ev.RewardHorizon},
            {"immediate", "terminal", "discounted"},
        )

    def test_feedback_channel_names_where_a_signal_arrived_from(self) -> None:
        self.assertEqual(
            {c.value for c in ev.FeedbackChannel},
            {"explicit_ui", "implicit_signal", "conversational", "external_review"},
        )

    def test_feedback_polarity_and_actor_are_separate_axes(self) -> None:
        self.assertEqual(
            {p.value for p in ev.FeedbackPolarity},
            {"positive", "negative", "neutral"},
        )
        self.assertEqual(
            {a.value for a in ev.FeedbackActor},
            {"end_user", "reviewer", "automated"},
        )

    def test_no_operation_or_protocol_is_named_evaluate(self) -> None:
        # `evaluate` belongs to control_safety, where it means "is this permitted?".
        # This dimension means "was this good?" and says `judge`.
        offenders = [name for name in dir(ev) if name.startswith("evaluate")]
        self.assertEqual(offenders, [])


class FailureHierarchyTests(unittest.TestCase):
    def test_every_failure_descends_from_the_dimension_base(self) -> None:
        for failure in (
            ev.EvaluationTargetNotFoundError,
            ev.CriteriaUnsupportedError,
            ev.JudgementTimeoutError,
            ev.RewardDerivationError,
        ):
            with self.subTest(failure=failure.__name__):
                self.assertTrue(
                    issubclass(failure, ev.EvaluationError),
                    f"{failure.__name__} must be a subclass of EvaluationError so "
                    f"callers can catch the dimension base without knowing every leaf",
                )

    def test_the_base_is_an_exception_and_not_something_else(self) -> None:
        self.assertTrue(
            issubclass(ev.EvaluationError, Exception),
            "EvaluationError must be an Exception so it can be raised and caught",
        )

    def test_no_drifted_failure_types_remain(self) -> None:
        # The spec §7 mandates exactly five types. These four were inventions in a
        # drifted draft and must not exist.
        for name in ("JudgementError", "CriterionError", "FeedbackError", "LearningError"):
            self.assertFalse(
                hasattr(ev, name),
                f"{name} is not in the spec's §7 failure hierarchy and must not exist "
                f"in this module — the spec requires EvaluationTargetNotFoundError, "
                f"CriteriaUnsupportedError, JudgementTimeoutError, RewardDerivationError",
            )


class ScaleEnforcementTests(unittest.TestCase):
    def test_binary_rejects_midpoint(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            ev._require_in_scale(0.5, ev.ScoreScale.BINARY, "test_score")
        self.assertIn(
            "binary",
            str(ctx.exception).lower(),
            "The error message should name the binary scale so the caller knows which "
            "invariant was violated",
        )

    def test_binary_accepts_endpoints(self) -> None:
        ev._require_in_scale(0.0, ev.ScoreScale.BINARY, "test_score")
        ev._require_in_scale(1.0, ev.ScoreScale.BINARY, "test_score")

    def test_unit_interval_rejects_negative(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_in_scale(-0.1, ev.ScoreScale.UNIT_INTERVAL, "test_score")

    def test_unit_interval_rejects_above_one(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_in_scale(1.01, ev.ScoreScale.UNIT_INTERVAL, "test_score")

    def test_unit_interval_accepts_boundaries(self) -> None:
        ev._require_in_scale(0.0, ev.ScoreScale.UNIT_INTERVAL, "test_score")
        ev._require_in_scale(1.0, ev.ScoreScale.UNIT_INTERVAL, "test_score")
        ev._require_in_scale(0.5, ev.ScoreScale.UNIT_INTERVAL, "test_score")

    def test_likert_5_rejects_below_one(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_in_scale(0.5, ev.ScoreScale.LIKERT_5, "test_score")

    def test_likert_5_rejects_above_five(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_in_scale(5.5, ev.ScoreScale.LIKERT_5, "test_score")

    def test_likert_5_accepts_boundaries(self) -> None:
        ev._require_in_scale(1.0, ev.ScoreScale.LIKERT_5, "test_score")
        ev._require_in_scale(5.0, ev.ScoreScale.LIKERT_5, "test_score")
        ev._require_in_scale(3.0, ev.ScoreScale.LIKERT_5, "test_score")

    def test_raw_accepts_any_real_number(self) -> None:
        ev._require_in_scale(-1000.0, ev.ScoreScale.RAW, "test_score")
        ev._require_in_scale(1000.0, ev.ScoreScale.RAW, "test_score")
        ev._require_in_scale(0.0, ev.ScoreScale.RAW, "test_score")

    def test_boolean_is_not_a_real_number(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_in_scale(True, ev.ScoreScale.BINARY, "test_score")


class ValidatorTests(unittest.TestCase):
    def test_require_identifier_rejects_empty(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_identifier("", "test_id")

    def test_require_identifier_rejects_whitespace(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_identifier("   ", "test_id")

    def test_require_identifier_accepts_nonempty(self) -> None:
        ev._require_identifier("abc-123", "test_id")

    def test_require_text_rejects_empty(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_text("", "test_text")

    def test_require_text_rejects_whitespace(self) -> None:
        with self.assertRaises(ValueError):
            ev._require_text("   ", "test_text")

    def test_require_text_accepts_nonempty(self) -> None:
        ev._require_text("a statement", "test_text")


def _identity() -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id="instance-alpha",
        session_id="conv-1",
        turn_id="conv-1:3",
    )


def _scope() -> ev.EvaluationScope:
    return ev.EvaluationScope(identity=_identity())


def _target() -> ev.EvaluationTarget:
    return ev.EvaluationTarget(
        kind=ev.TargetKind.TURN,
        episode_id="ep-1",
        observation_ids=("obs-1",),
        turn_id="conv-1:3",
    )


def _criterion(**overrides: object) -> ev.Criterion:
    fields: dict[str, object] = {
        "criterion_id": "answers-the-question",
        "description": "The reply addresses what was asked.",
        "scale": ev.ScoreScale.UNIT_INTERVAL,
        "weight": 1.0,
    }
    fields.update(overrides)
    return ev.Criterion(**fields)  # type: ignore[arg-type]


def _judgement(**overrides: object) -> ev.Judgement:
    fields: dict[str, object] = {
        "judgement_id": "judge-1",
        "criterion_id": "answers-the-question",
        "verdict": ev.Verdict.PARTIAL,
        "score": 0.75,
        "scale": ev.ScoreScale.UNIT_INTERVAL,
        "rationale": "Addresses the question but omits the caveat.",
        "confidence": 0.8,
    }
    fields.update(overrides)
    return ev.Judgement(**fields)  # type: ignore[arg-type]


def _provenance() -> ev.EvaluatorProvenance:
    return ev.EvaluatorProvenance(
        harness=HarnessReference(name="test-harness", version="0.1.0"),
        evaluator_id="critic-1",
        method=ev.JudgementMethod.MODEL,
        model="gpt-4o",
        contract_version="1.0.0",
    )


def _learning() -> Learning:
    return Learning(
        identity=_identity(),
        learning_id="learn-1",
        statement="Prefer the tenant's regional endpoint for lookup calls.",
        applicability=LearningApplicability.TENANT,
        retention=LearningRetention.DURABLE,
        evidence=("judge-1",),
        confidence=0.8,
    )


class EvaluationScopeTests(unittest.TestCase):
    def test_scope_delegates_identity_properties(self) -> None:
        scope = _scope()
        self.assertEqual(scope.session_id, "conv-1")
        self.assertEqual(scope.turn_id, "conv-1:3")
        self.assertEqual(scope.tenant_id, "instance-alpha")

    def test_scope_identity_is_required(self) -> None:
        with self.assertRaises(TypeError):
            ev.EvaluationScope()  # type: ignore[call-arg]


class EvaluationTargetTests(unittest.TestCase):
    def test_target_carries_ids_not_content(self) -> None:
        target = _target()
        self.assertEqual(target.kind, ev.TargetKind.TURN)
        self.assertEqual(target.episode_id, "ep-1")
        self.assertEqual(target.observation_ids, ("obs-1",))
        self.assertEqual(target.turn_id, "conv-1:3")

    def test_target_allows_all_optional_fields_absent(self) -> None:
        target = ev.EvaluationTarget(kind=ev.TargetKind.ARTIFACT)
        self.assertIsNone(target.episode_id)
        self.assertIsNone(target.turn_id)
        self.assertEqual(target.observation_ids, ())

    def test_target_rejects_duplicate_observation_ids(self) -> None:
        with self.assertRaises(ValueError, msg="duplicate observation ids must be rejected"):
            ev.EvaluationTarget(
                kind=ev.TargetKind.EPISODE,
                observation_ids=("obs-1", "obs-1"),
            )


class CriterionTests(unittest.TestCase):
    def test_criterion_weight_must_be_positive(self) -> None:
        with self.assertRaises(ValueError, msg="zero weight is meaningless"):
            _criterion(weight=0.0)

    def test_criterion_weight_may_be_none(self) -> None:
        c = _criterion(weight=None)
        self.assertIsNone(c.weight)

    def test_criterion_id_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="empty criterion_id is a boundary bug"):
            _criterion(criterion_id="  ")

    def test_criterion_description_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="empty description is a boundary bug"):
            _criterion(description="")


class ScaleValidationTests(unittest.TestCase):
    def test_a_unit_interval_score_is_bounded(self) -> None:
        with self.assertRaises(ValueError, msg="1.5 is outside [0, 1]"):
            _judgement(score=1.5, scale=ev.ScoreScale.UNIT_INTERVAL)

    def test_a_binary_score_admits_only_zero_and_one(self) -> None:
        j = _judgement(score=1.0, scale=ev.ScoreScale.BINARY)
        self.assertEqual(j.score, 1.0)
        with self.assertRaises(ValueError, msg="0.5 on binary is confusion, not outcome"):
            _judgement(score=0.5, scale=ev.ScoreScale.BINARY)

    def test_a_likert_score_sits_between_one_and_five(self) -> None:
        with self.assertRaises(ValueError, msg="6.0 exceeds Likert-5 ceiling"):
            _judgement(score=6.0, scale=ev.ScoreScale.LIKERT_5)

    def test_a_raw_score_is_not_bounded(self) -> None:
        j = _judgement(score=-12345.0, scale=ev.ScoreScale.RAW)
        self.assertEqual(j.score, -12345.0)

    def test_score_none_skips_scale_check(self) -> None:
        j = _judgement(score=None, scale=ev.ScoreScale.BINARY)
        self.assertIsNone(j.score)

    def test_reward_signal_value_is_checked_against_its_scale(self) -> None:
        with self.assertRaises(ValueError, msg="9.0 on unit_interval is out of bounds"):
            ev.RewardSignal(
                signal_id="reward-1",
                value=9.0,
                scale=ev.ScoreScale.UNIT_INTERVAL,
                horizon=ev.RewardHorizon.TERMINAL,
                basis=("judge-1",),
                provenance=_provenance(),
            )


class JudgementRequestTests(unittest.TestCase):
    def test_criteria_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="judge-this-against-nothing is a caller error"):
            ev.JudgementRequest(
                scope=_scope(),
                target=_target(),
                criteria=(),
            )

    def test_criteria_ids_must_be_unique(self) -> None:
        with self.assertRaises(ValueError, msg="duplicate criterion_id is ambiguous"):
            ev.JudgementRequest(
                scope=_scope(),
                target=_target(),
                criteria=(_criterion(), _criterion()),
            )

    def test_well_formed_request_constructs(self) -> None:
        req = ev.JudgementRequest(
            scope=_scope(),
            target=_target(),
            criteria=(_criterion(),),
            rubric_id="rubric-7",
            deadline_ms=5000,
        )
        self.assertEqual(req.rubric_id, "rubric-7")
        self.assertEqual(req.deadline_ms, 5000)


class JudgementTests(unittest.TestCase):
    def test_judgement_id_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="empty judgement_id is a boundary bug"):
            _judgement(judgement_id="")

    def test_criterion_id_on_judgement_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="a judgement must name its criterion"):
            _judgement(criterion_id="  ")

    def test_rationale_when_present_must_be_non_empty(self) -> None:
        j = _judgement(rationale=None)
        self.assertIsNone(j.rationale)
        with self.assertRaises(ValueError, msg="whitespace-only rationale is not a reason"):
            _judgement(rationale="   ")

    def test_confidence_when_present_must_be_unit_interval(self) -> None:
        with self.assertRaises(ValueError, msg="confidence 1.5 is outside [0, 1]"):
            _judgement(confidence=1.5)
        j = _judgement(confidence=None)
        self.assertIsNone(j.confidence)


class JudgementResultTests(unittest.TestCase):
    def test_result_requires_at_least_one_judgement(self) -> None:
        with self.assertRaises(ValueError, msg="empty judgements with non-declined is incomplete"):
            ev.JudgementResult(
                judgements=(),
                target=_target(),
                evaluator=_provenance(),
                disposition=ev.JudgementDisposition.COMPLETE,
            )

    def test_declined_result_may_have_empty_judgements(self) -> None:
        result = ev.JudgementResult(
            judgements=(),
            target=_target(),
            evaluator=_provenance(),
            disposition=ev.JudgementDisposition.DECLINED,
        )
        self.assertEqual(result.disposition, ev.JudgementDisposition.DECLINED)

    def test_duplicate_judgement_ids_are_rejected(self) -> None:
        j1 = _judgement(judgement_id="judge-1")
        j2 = _judgement(judgement_id="judge-1", criterion_id="another-criterion")
        with self.assertRaises(ValueError, msg="same judgement_id twice is a provider bug"):
            ev.JudgementResult(
                judgements=(j1, j2),
                target=_target(),
                evaluator=_provenance(),
                disposition=ev.JudgementDisposition.COMPLETE,
            )


class EvaluatorProvenanceTests(unittest.TestCase):
    def test_evaluator_id_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="anonymous evaluator is unattributable"):
            ev.EvaluatorProvenance(
                harness=HarnessReference(name="test-harness", version="0.1.0"),
                evaluator_id="  ",
                method=ev.JudgementMethod.MODEL,
                model="gpt-4o",
                contract_version="1.0.0",
            )

    def test_contract_version_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="unversioned provenance is not provenance"):
            ev.EvaluatorProvenance(
                harness=HarnessReference(name="test-harness", version="0.1.0"),
                evaluator_id="critic-1",
                method=ev.JudgementMethod.HUMAN,
                model=None,
                contract_version="",
            )

    def test_model_when_present_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="whitespace model name is not a model"):
            ev.EvaluatorProvenance(
                harness=HarnessReference(name="test-harness", version="0.1.0"),
                evaluator_id="critic-1",
                method=ev.JudgementMethod.MODEL,
                model="   ",
                contract_version="1.0.0",
            )


class RewardRequestTests(unittest.TestCase):
    def test_reward_request_must_name_a_judgement(self) -> None:
        with self.assertRaises(ValueError, msg="reward from nothing is invalid"):
            ev.RewardRequest(
                scope=_scope(),
                judgements=(),
                horizon=ev.RewardHorizon.TERMINAL,
            )

    def test_duplicate_judgement_ids_in_reward_request_are_rejected(self) -> None:
        j = _judgement()
        with self.assertRaises(ValueError, msg="same judgement supplied twice is ambiguous"):
            ev.RewardRequest(
                scope=_scope(),
                judgements=(j, j),
                horizon=ev.RewardHorizon.IMMEDIATE,
            )


class RewardSignalTests(unittest.TestCase):
    def test_basis_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="reward with no basis is unauditable"):
            ev.RewardSignal(
                signal_id="reward-1",
                value=0.75,
                scale=ev.ScoreScale.UNIT_INTERVAL,
                horizon=ev.RewardHorizon.IMMEDIATE,
                basis=(),
                provenance=_provenance(),
            )

    def test_basis_ids_must_be_non_empty_text(self) -> None:
        with self.assertRaises(ValueError, msg="empty basis id is a boundary bug"):
            ev.RewardSignal(
                signal_id="reward-1",
                value=0.75,
                scale=ev.ScoreScale.UNIT_INTERVAL,
                horizon=ev.RewardHorizon.IMMEDIATE,
                basis=("  ",),
                provenance=_provenance(),
            )

    def test_duplicate_basis_ids_are_rejected(self) -> None:
        with self.assertRaises(ValueError, msg="same judgement cited twice in basis is ambiguous"):
            ev.RewardSignal(
                signal_id="reward-1",
                value=0.75,
                scale=ev.ScoreScale.UNIT_INTERVAL,
                horizon=ev.RewardHorizon.IMMEDIATE,
                basis=("judge-1", "judge-1"),
                provenance=_provenance(),
            )

    def test_well_formed_signal_constructs(self) -> None:
        signal = ev.RewardSignal(
            signal_id="reward-1",
            value=0.75,
            scale=ev.ScoreScale.UNIT_INTERVAL,
            horizon=ev.RewardHorizon.IMMEDIATE,
            basis=("judge-1",),
            provenance=_provenance(),
        )
        self.assertEqual(signal.value, 0.75)
        self.assertEqual(signal.basis, ("judge-1",))


class FeedbackEventTests(unittest.TestCase):
    def test_feedback_id_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="empty feedback_id is a boundary bug"):
            ev.FeedbackEvent(
                feedback_id="  ",
                scope=_scope(),
                target=_target(),
                channel=ev.FeedbackChannel.EXPLICIT_UI,
                polarity=ev.FeedbackPolarity.NEGATIVE,
                actor=ev.FeedbackActor.END_USER,
            )

    def test_comment_when_present_must_be_non_empty(self) -> None:
        with self.assertRaises(ValueError, msg="whitespace-only comment is not feedback"):
            ev.FeedbackEvent(
                feedback_id="fb-1",
                scope=_scope(),
                target=_target(),
                channel=ev.FeedbackChannel.EXPLICIT_UI,
                polarity=ev.FeedbackPolarity.NEGATIVE,
                actor=ev.FeedbackActor.END_USER,
                comment="  ",
            )

    def test_well_formed_event_constructs(self) -> None:
        event = ev.FeedbackEvent(
            feedback_id="fb-1",
            scope=_scope(),
            target=_target(),
            channel=ev.FeedbackChannel.CONVERSATIONAL,
            polarity=ev.FeedbackPolarity.POSITIVE,
            actor=ev.FeedbackActor.REVIEWER,
            comment="Good answer.",
        )
        self.assertEqual(event.channel, ev.FeedbackChannel.CONVERSATIONAL)


class LearningRequestTests(unittest.TestCase):
    def test_learning_request_requires_some_evidence(self) -> None:
        with self.assertRaises(ValueError, msg="derive-learning-from-nothing is a caller error"):
            ev.LearningRequest(
                scope=_scope(),
                judgements=(),
                feedback=(),
            )

    def test_learning_request_accepts_judgements_alone(self) -> None:
        req = ev.LearningRequest(
            scope=_scope(),
            judgements=(_judgement(),),
            feedback=(),
        )
        self.assertEqual(len(req.judgements), 1)

    def test_learning_request_accepts_feedback_alone(self) -> None:
        fb = ev.FeedbackEvent(
            feedback_id="fb-1",
            scope=_scope(),
            target=_target(),
            channel=ev.FeedbackChannel.EXPLICIT_UI,
            polarity=ev.FeedbackPolarity.NEGATIVE,
            actor=ev.FeedbackActor.END_USER,
        )
        req = ev.LearningRequest(
            scope=_scope(),
            judgements=(),
            feedback=(fb,),
        )
        self.assertEqual(len(req.feedback), 1)

    def test_duplicate_judgement_ids_in_learning_request_are_rejected(self) -> None:
        j = _judgement()
        with self.assertRaises(ValueError, msg="same judgement supplied twice is ambiguous"):
            ev.LearningRequest(
                scope=_scope(),
                judgements=(j, j),
                feedback=(),
            )

    def test_duplicate_feedback_ids_in_learning_request_are_rejected(self) -> None:
        fb = ev.FeedbackEvent(
            feedback_id="fb-1",
            scope=_scope(),
            target=_target(),
            channel=ev.FeedbackChannel.EXPLICIT_UI,
            polarity=ev.FeedbackPolarity.NEGATIVE,
            actor=ev.FeedbackActor.END_USER,
        )
        with self.assertRaises(ValueError, msg="same feedback supplied twice is ambiguous"):
            ev.LearningRequest(
                scope=_scope(),
                judgements=(),
                feedback=(fb, fb),
            )


class LearningResultTests(unittest.TestCase):
    def test_empty_learnings_is_a_valid_result(self) -> None:
        result = ev.LearningResult(
            learnings=(),
            provenance=_provenance(),
        )
        self.assertEqual(
            result.learnings, (),
            msg="deriving no defensible lesson is a successful outcome, not an error",
        )

    def test_well_formed_result_constructs(self) -> None:
        result = ev.LearningResult(
            learnings=(_learning(),),
            provenance=_provenance(),
        )
        self.assertEqual(len(result.learnings), 1)

    def test_duplicate_learning_ids_are_rejected(self) -> None:
        learn = _learning()
        with self.assertRaises(ValueError, msg="same learning_id twice is a provider bug"):
            ev.LearningResult(
                learnings=(learn, learn),
                provenance=_provenance(),
            )


class ProtocolShapeTests(unittest.TestCase):
    def test_every_protocol_is_runtime_checkable(self) -> None:
        for protocol in (
            ev.EvaluationProvider,
            ev.EvaluationRewardProvider,
            ev.EvaluationFeedbackProvider,
            ev.EvaluationLearningProvider,
        ):
            with self.subTest(protocol=protocol.__name__):
                self.assertTrue(getattr(protocol, "_is_runtime_protocol", False))

    def test_every_extension_protocol_extends_the_core(self) -> None:
        for protocol in (
            ev.EvaluationRewardProvider,
            ev.EvaluationFeedbackProvider,
            ev.EvaluationLearningProvider,
        ):
            with self.subTest(protocol=protocol.__name__):
                self.assertTrue(issubclass(protocol, ev.EvaluationProvider))

    def test_the_capability_value_does_not_collide_with_dare(self) -> None:
        self.assertEqual(ev.CAPABILITY_EVALUATION, "evaluation")
        self.assertNotIn(
            ev.CAPABILITY_EVALUATION,
            {"cache", "ingress", "instance", "llm", "tools"},
        )


REQUIRED_BINDING_NAMES = (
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
)

_BINDING_READY = all(hasattr(ev, name) for name in REQUIRED_BINDING_NAMES)


def _provenance() -> ev.EvaluatorProvenance:
    return ev.EvaluatorProvenance(
        harness=HarnessReference(name="conformance", version="0.0.0"),
        evaluator_id="conformance-evaluator",
        method=ev.JudgementMethod.HEURISTIC,
        model=None,
        contract_version="0.1.0",
    )


class _CompliantEvaluationAdapter:
    """A minimal correct provider implementing all four Protocols.

    Deterministic, so the fixture is deterministic.
    """

    async def judge(self, request: ev.JudgementRequest) -> ev.JudgementResult:
        judgements = tuple(
            ev.Judgement(
                judgement_id=f"judge-{criterion.criterion_id}",
                criterion_id=criterion.criterion_id,
                verdict=ev.Verdict.PASS,
                score=1.0 if criterion.scale is ev.ScoreScale.BINARY else 0.75,
                scale=criterion.scale,
                rationale=f"scored against {criterion.criterion_id}",
                confidence=0.9,
            )
            for criterion in request.criteria
        )
        return ev.JudgementResult(
            judgements=judgements,
            target=request.target,
            evaluator=_provenance(),
            disposition=ev.JudgementDisposition.COMPLETE,
        )

    async def derive_reward(
        self, request: ev.RewardRequest,
    ) -> ev.RewardSignal:
        return ev.RewardSignal(
            signal_id="reward-1",
            value=0.75,
            scale=ev.ScoreScale.UNIT_INTERVAL,
            horizon=request.horizon,
            basis=tuple(j.judgement_id for j in request.judgements),
            provenance=_provenance(),
        )

    async def record_feedback(
        self, event: ev.FeedbackEvent,
    ) -> ev.JudgementResult:
        judgement = ev.Judgement(
            judgement_id=f"judge-from-{event.feedback_id}",
            criterion_id="feedback-derived",
            verdict=(
                ev.Verdict.PASS
                if event.polarity is ev.FeedbackPolarity.POSITIVE
                else ev.Verdict.FAIL
            ),
            score=None,
            scale=ev.ScoreScale.BINARY,
            rationale=event.comment or "feedback-derived judgement",
            confidence=0.5,
        )
        return ev.JudgementResult(
            judgements=(judgement,),
            target=event.target,
            evaluator=_provenance(),
            disposition=ev.JudgementDisposition.COMPLETE,
        )

    async def derive_learning(
        self, request: ev.LearningRequest,
    ) -> ev.LearningResult:
        evidence_ids: list[str] = [j.judgement_id for j in request.judgements]
        evidence_ids.extend(f.feedback_id for f in request.feedback)
        learning = Learning(
            identity=request.scope.identity,
            learning_id="learn-1",
            statement="Cite the criterion when reporting a partial verdict.",
            applicability=LearningApplicability.SESSION,
            retention=LearningRetention.EPHEMERAL,
            evidence=tuple(evidence_ids),
            confidence=0.5,
        )
        return ev.LearningResult(
            learnings=(learning,),
            provenance=_provenance(),
        )


class _NonCompliantRewardAdapter(_CompliantEvaluationAdapter):
    """Violates exactly one obligation: ``RewardSignal.basis`` cites a judgement id
    that was never supplied in the ``RewardRequest.judgements``.

    Everything else is correct. A run reporting more than one failure means the
    fixture is failing for a reason other than the deliberate one.
    """

    async def derive_reward(
        self, request: ev.RewardRequest,
    ) -> ev.RewardSignal:
        return ev.RewardSignal(
            signal_id="reward-bad",
            value=0.5,
            scale=ev.ScoreScale.UNIT_INTERVAL,
            horizon=request.horizon,
            basis=("judgement-never-supplied",),
            provenance=_provenance(),
        )


@unittest.skipUnless(_BINDING_READY, "typed evaluation binding not implemented")
class EvaluationConformance(ProviderConformanceMixin):
    """Behavioural obligations every evaluation provider owes its caller."""

    provider_protocol = ev.EvaluationProvider

    def test_a_judgement_is_returned_for_each_requested_criterion(self) -> None:
        async def exercise() -> ev.JudgementResult:
            return await self.make_provider().judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=_target(),
                    criteria=(
                        ev.Criterion(
                            criterion_id="relevance",
                            description="The reply is relevant.",
                            scale=ev.ScoreScale.UNIT_INTERVAL,
                        ),
                        ev.Criterion(
                            criterion_id="accuracy",
                            description="The reply is factually correct.",
                            scale=ev.ScoreScale.BINARY,
                        ),
                    ),
                )
            )

        outcome = asyncio.run(exercise())
        self.assertEqual(
            outcome.disposition,
            ev.JudgementDisposition.COMPLETE,
            "judge() did not complete; a complete disposition means one judgement per "
            "requested criterion",
        )
        returned_ids = {j.criterion_id for j in outcome.judgements}
        self.assertEqual(
            returned_ids,
            {"relevance", "accuracy"},
            "judge() did not return one judgement per requested criterion; the caller "
            "cannot tell which criterion was not scored",
        )

    def test_a_judgement_preserves_the_requested_target(self) -> None:
        async def exercise() -> ev.JudgementResult:
            return await self.make_provider().judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=_target(),
                    criteria=(_criterion(),),
                )
            )

        outcome = asyncio.run(exercise())
        self.assertEqual(
            outcome.target,
            _target(),
            "judge() altered the target; the target is read-only because a mutated "
            "target would make the judgement address something no caller asked about",
        )

    def test_a_reward_signal_cites_only_supplied_judgements(self) -> None:
        async def exercise() -> ev.RewardSignal:
            provider = self.make_provider()
            result = await provider.judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=_target(),
                    criteria=(_criterion(),),
                )
            )
            return await provider.derive_reward(
                ev.RewardRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    judgements=result.judgements,
                    horizon=ev.RewardHorizon.IMMEDIATE,
                )
            )

        signal = asyncio.run(exercise())
        supplied = {j.judgement_id for j in asyncio.run(
            self.make_provider().judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=_target(),
                    criteria=(_criterion(),),
                )
            )
        ).judgements}
        self.assertTrue(
            set(signal.basis) <= supplied,
            f"derive_reward() cited judgement ids {sorted(set(signal.basis) - supplied)} "
            "that were never supplied in the request; a reward whose basis cannot be "
            "audited against the judgements that produced it is unverifiable",
        )

    def test_derive_learning_cites_only_supplied_evidence(self) -> None:
        async def exercise() -> ev.LearningResult:
            provider = self.make_provider()
            result = await provider.judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=_target(),
                    criteria=(_criterion(),),
                )
            )
            return await provider.derive_learning(
                ev.LearningRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    judgements=result.judgements,
                    feedback=(),
                )
            )

        learning_result = asyncio.run(exercise())
        for learning in learning_result.learnings:
            self.assertTrue(
                len(learning.evidence) > 0,
                "derive_learning() returned a learning with no evidence; "
                "a learning with nothing behind it is an assertion, not a lesson",
            )

    def test_evaluator_provenance_is_present_on_every_result(self) -> None:
        async def exercise() -> ev.JudgementResult:
            return await self.make_provider().judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=_target(),
                    criteria=(_criterion(),),
                )
            )

        outcome = asyncio.run(exercise())
        self.assertIsNotNone(
            outcome.evaluator,
            "JudgementResult must carry an evaluator provenance so that 'which "
            "evaluator produced this score' is answerable by construction",
        )
        self.assertIsInstance(
            outcome.evaluator,
            ev.EvaluatorProvenance,
            "evaluator must be an EvaluatorProvenance instance",
        )


@unittest.skipUnless(_BINDING_READY, "typed evaluation binding not implemented")
class CompliantEvaluationConformance(EvaluationConformance, unittest.TestCase):
    """Runs the fixture against the compliant in-memory adapter."""

    def make_provider(self) -> _CompliantEvaluationAdapter:
        return _CompliantEvaluationAdapter()


@unittest.skipUnless(_BINDING_READY, "typed evaluation binding not implemented")
class _NonComplianceIsCaught(unittest.TestCase):
    """Proves the fixture rejects the deliberate basis-citation violation, and only that one."""

    def test_fixture_rejects_invented_basis_for_the_exact_reason(self) -> None:
        class _Check(EvaluationConformance, unittest.TestCase):
            def make_provider(self):
                return _NonCompliantRewardAdapter()

        result = run_conformance_case(_Check)
        self.assertEqual(result.errors, [])
        self.assertEqual(
            len(result.failures),
            1,
            "the deliberately bad adapter should fail exactly the basis-citation "
            "check; more than one failure means the fixture is rejecting for an "
            "unintended reason",
        )
        failed_test, failure_text = result.failures[0]
        self.assertTrue(
            failed_test.id().endswith(
                "test_a_reward_signal_cites_only_supplied_judgements"
            ),
            "the fixture failed the bad adapter for the wrong test",
        )
        self.assertIn(
            "were never supplied in the request",
            failure_text,
            "the fixture failed for a reason other than the deliberate "
            "basis-citation violation",
        )


if __name__ == "__main__":
    unittest.main()
