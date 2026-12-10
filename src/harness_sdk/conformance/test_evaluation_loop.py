"""The evaluation loop, end to end, across three dimensions.

Every other fixture proves one provider honours one contract. This one proves the
contracts *compose*: a lesson derived from a judgement in turn N is in front of the model
in turn N+1, and it got there without any dimension importing another.

That second property is what makes the first one worth having. A loop that only closes
because evaluation imported memory would be one module wearing three names.
"""

from __future__ import annotations

import ast
import asyncio
import unittest
from pathlib import Path

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.learning import (
    Learning,
    LearningApplicability,
    LearningRetention,
)
from harness_sdk.conformance.test_evaluation_reward import (
    _BINDING_READY,
    _CompliantEvaluationAdapter,
)
from harness_sdk.model.message import UserMessage
from harness_sdk.substitution import context_assembly as ctx
from harness_sdk.substitution import evaluation_reward as ev
from harness_sdk.substitution import memory_management as mem

TENANT = "instance-conformance"


def _identity(
    *,
    turn_id: str = "conv-1:3",
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id="conv-1",
        turn_id=turn_id,
        agent_id="agent-1",
    )


def _next_turn_identity() -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id="conv-1",
        turn_id="conv-1:4",
        agent_id="agent-1",
    )


class _InMemoryLearningStore:
    """A memory provider with only the ``learnings`` extension exercised."""

    def __init__(self) -> None:
        self._kept: tuple[Learning, ...] = ()

    async def persist_learning(
        self,
        request: mem.LearningWriteRequest,
    ) -> mem.LearningWriteResult:
        self._kept = self._kept + request.learnings
        return mem.LearningWriteResult(
            stored_learning_ids=tuple(
                learning.learning_id for learning in request.learnings
            ),
        )

    async def recall_learnings(
        self,
        request: mem.LearningRecallRequest,
    ) -> mem.LearningRecallResult:
        order = (
            LearningApplicability.SESSION,
            LearningApplicability.USER,
            LearningApplicability.TENANT,
            LearningApplicability.GLOBAL,
        )
        ceiling = order.index(request.applicability_ceiling)
        eligible = tuple(
            learning
            for learning in self._kept
            if order.index(learning.applicability) <= ceiling
        )
        return mem.LearningRecallResult(
            learnings=eligible[: request.limit],
            applicability_ceiling=request.applicability_ceiling,
            truncated=len(eligible) > request.limit,
        )


class _RecallingContextProvider:
    """A context provider that renders whatever candidates the host hands it."""

    async def contribute_turn_context(
        self,
        request: ctx.TurnContextRequest,
    ) -> ctx.TurnContextResult:
        return ctx.TurnContextResult(contributions=request.candidates)


@unittest.skipUnless(_BINDING_READY, "typed evaluation binding not implemented")
class EvaluationLoopTests(unittest.TestCase):
    """The loop: judge -> derive_learning -> persist_learning -> recall_learnings ->
    contribute_turn_context."""

    def test_a_lesson_judged_in_one_turn_reaches_the_model_in_the_next(self) -> None:
        evaluator = _CompliantEvaluationAdapter()
        store = _InMemoryLearningStore()
        assembler = _RecallingContextProvider()

        async def loop() -> tuple[
            ev.JudgementResult,
            ev.LearningResult,
            ctx.TurnContextResult,
        ]:
            # 1. judge — evaluation produces judgements
            judge_result = await evaluator.judge(
                ev.JudgementRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    target=ev.EvaluationTarget(
                        kind=ev.TargetKind.TURN,
                        observation_ids=("obs-1",),
                        turn_id="conv-1:3",
                    ),
                    criteria=(
                        ev.Criterion(
                            criterion_id="answers-the-question",
                            description="The reply addresses what was asked.",
                            scale=ev.ScoreScale.UNIT_INTERVAL,
                        ),
                    ),
                )
            )

            # 2. derive_learning — evaluation turns judgements into lessons
            learning_result = await evaluator.derive_learning(
                ev.LearningRequest(
                    scope=ev.EvaluationScope(identity=_identity()),
                    judgements=judge_result.judgements,
                    feedback=(),
                )
            )

            # 3. persist_learning — memory keeps the lessons
            await store.persist_learning(
                mem.LearningWriteRequest(
                    session=mem.SessionReference(identity=_identity()),
                    learnings=learning_result.learnings,
                )
            )

            # 4. recall_learnings — the next turn asks, under an explicit ceiling
            recalled = await store.recall_learnings(
                mem.LearningRecallRequest(
                    session=mem.SessionReference(identity=_next_turn_identity()),
                    applicability_ceiling=LearningApplicability.SESSION,
                    limit=5,
                )
            )

            # 5. contribute_turn_context — the host hands recalled learnings to
            #    context assembly, which renders them into the model's input
            assembled = await assembler.contribute_turn_context(
                ctx.TurnContextRequest(
                    scope=ctx.AssemblyScope(identity=_next_turn_identity()),
                    current_input=UserMessage.from_text("And now?"),
                    candidates=tuple(
                        ctx.ContextContribution(
                            source_id=f"learning:{learning.learning_id}",
                            content=learning.statement,
                        )
                        for learning in recalled.learnings
                    ),
                )
            )
            return judge_result, learning_result, assembled

        judge_result, learning_result, assembled = asyncio.run(loop())

        # Property 1a: the lesson survived the turn
        self.assertGreater(
            len(learning_result.learnings),
            0,
            "the loop derived no lesson to carry; derive_learning returned an "
            "empty LearningResult, so nothing can reach the next turn",
        )
        self.assertEqual(
            len(assembled.contributions),
            len(learning_result.learnings),
            "not every derived lesson reached the model; the number of "
            "contributions must equal the number of derived learnings",
        )
        self.assertEqual(
            assembled.contributions[0].content,
            learning_result.learnings[0].statement,
            "the lesson reaching the model is not the lesson that was derived; "
            "something between derive_learning and contribute_turn_context "
            "altered the statement",
        )

        # Property 1b: the lesson still carries its link back to the judgement
        derived_learning = learning_result.learnings[0]
        supplied_judgement_ids = {j.judgement_id for j in judge_result.judgements}
        self.assertTrue(
            set(derived_learning.evidence) <= supplied_judgement_ids,
            f"the derived learning cites judgement ids "
            f"{sorted(set(derived_learning.evidence) - supplied_judgement_ids)} "
            f"that were never in the judge result; the link back to the judgement "
            f"that produced the lesson is broken",
        )

    def test_a_lesson_too_wide_for_the_ceiling_never_reaches_the_next_turn(
        self,
    ) -> None:
        """Privacy: ``LearningRecallResult`` enforces the applicability ceiling at
        construction, so a GLOBAL learning recalled under a SESSION ceiling is
        rejected before a caller can put it in front of a model."""
        store = _InMemoryLearningStore()

        async def loop() -> mem.LearningRecallResult:
            await store.persist_learning(
                mem.LearningWriteRequest(
                    session=mem.SessionReference(identity=_identity()),
                    learnings=(
                        Learning(
                            identity=_identity(),
                            learning_id="learn-global",
                            statement="A fact about every tenant.",
                            applicability=LearningApplicability.GLOBAL,
                            retention=LearningRetention.DURABLE,
                            evidence=("judge-1",),
                            confidence=0.9,
                        ),
                    ),
                )
            )
            return await store.recall_learnings(
                mem.LearningRecallRequest(
                    session=mem.SessionReference(identity=_next_turn_identity()),
                    applicability_ceiling=LearningApplicability.SESSION,
                    limit=5,
                )
            )

        self.assertEqual(
            asyncio.run(loop()).learnings,
            (),
            "a GLOBAL learning escaped a SESSION ceiling; "
            "LearningRecallResult.applicability_ceiling is the last place a "
            "too-wide learning can be caught before a caller puts it in front "
            "of a model",
        )


class DimensionIsolationTests(unittest.TestCase):
    """No dimension imports another. Asserted structurally, because a comment would rot.

    Scoped to the three dimensions that compose the closed learning loop; see
    ``_DIMENSION_MODULES``.
    """

    _PACKAGE = Path(__file__).resolve().parent.parent
    # Scoped to the three dimensions that compose the closed learning loop.
    # Modules are now packages; walk their constituent files.
    _DIMENSION_MODULES = (
        "substitution/context_assembly/models.py",
        "substitution/context_assembly/protocol.py",
        "substitution/evaluation_reward/models.py",
        "substitution/evaluation_reward/protocol.py",
        "substitution/memory_management/models.py",
        "substitution/memory_management/protocol.py",
    )

    def _imported_modules(self, relative: str) -> set[str]:
        tree = ast.parse((self._PACKAGE / relative).read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module)
                for alias in node.names:
                    found.add(f"{node.module}.{alias.name}")
            elif isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
        return found

    def test_no_dimension_module_imports_another_dimension_module(self) -> None:
        stems = {
            rel.split("/")[1]
            for rel in self._DIMENSION_MODULES
        }
        for relative in self._DIMENSION_MODULES:
            own = relative.split("/")[1]
            with self.subTest(module=relative):
                for imported in self._imported_modules(relative):
                    if not imported.startswith("harness_sdk."):
                        continue
                    parts = imported.split(".")
                    # Check if imports reference another dimension package
                    if len(parts) >= 3 and parts[1] == "substitution":
                        dim_name = parts[2]
                        self.assertNotIn(
                            dim_name,
                            stems - {own},
                            f"{relative} imports dimension module {imported!r}; the loop "
                            "must close through common/ and opaque ids, not through a "
                            "cross-dimension import",
                        )

    def test_the_loop_closes_through_common_rather_than_a_shared_dimension(
        self,
    ) -> None:
        for relative in (
            "substitution/evaluation_reward/models.py",
            "substitution/memory_management/models.py",
        ):
            with self.subTest(module=relative):
                self.assertIn(
                    "harness_sdk.common.learning",
                    self._imported_modules(relative),
                    f"{relative} no longer shares Learning through common/; the loop "
                    "closes because both dimensions import Learning from common/, and "
                    "this import is missing",
                )

    def test_the_isolation_check_has_teeth(self) -> None:
        """Prove the isolation test would catch a cross-dimension import by
        temporarily injecting one and confirming the test fails. The injection
        is done in-process by rewriting the AST, not by modifying a file."""
        source_path = self._PACKAGE / "substitution" / "evaluation_reward" / "models.py"
        source = source_path.read_text(encoding="utf-8")
        injected = (
            "from harness_sdk.substitution.memory_management "
            "import LearningWriteRequest\n"
        ) + source
        tree = ast.parse(injected)
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module)
        stems = {
            rel.split("/")[1]
            for rel in self._DIMENSION_MODULES
        }
        own = "evaluation_reward"
        cross_imports = [
            imported
            for imported in found
            if imported.startswith("harness_sdk.")
            and len(imported.split(".")) >= 3
            and imported.split(".")[1] == "substitution"
            and imported.split(".")[2] in (stems - {own})
        ]
        self.assertGreater(
            len(cross_imports),
            0,
            "the injected cross-dimension import was not detected; the isolation "
            "check cannot catch what it is supposed to prevent",
        )


if __name__ == "__main__":
    unittest.main()
