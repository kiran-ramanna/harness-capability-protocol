"""Conformance: the shared artifact vocabulary, and the seam it closes.

Two dimensions had each built a reference to offloaded content, in different terms and
with different rigour. These tests pin the three things that were previously left to
whoever wired them together:

* both records project onto the same core, so a host can compare them;
* every reference states a lifetime, so a consumer knows whether it may keep the
  locator;
* both records validate their identity and locator, so an unusable reference is
  rejected where it is constructed rather than where it is dereferenced.

The third is a *tightening*: ``CompactionArtifact`` previously had no ``__post_init__``
at all and accepted an empty locator. Those tests are written to fail loudly if the
validation is ever removed, because the failure it prevents is silent and remote.
"""

# mypy: disable-error-code="arg-type,attr-defined,misc,no-any-return,no-redef"

from __future__ import annotations

import dataclasses
import unittest

from harness_sdk.common.artifact import ArtifactLifetime, ArtifactReference
from harness_sdk.federation.tool_ecosystem import ToolArtifactReference
from harness_sdk.substitution.memory_management import CompactionArtifact


class ArtifactLifetimeTests(unittest.TestCase):
    """The ordering is the whole point; an unordered lifetime answers nothing."""

    def test_lifetimes_widen_in_a_known_order(self) -> None:
        self.assertLess(
            ArtifactLifetime.TURN.rank, ArtifactLifetime.SESSION.rank
        )
        self.assertLess(
            ArtifactLifetime.SESSION.rank, ArtifactLifetime.DURABLE.rank
        )

    def test_every_lifetime_is_ranked(self) -> None:
        # A member added to the enum but not to the order tuple would raise on
        # `.rank`, which is a worse failure than this assertion.
        ranks = sorted(member.rank for member in ArtifactLifetime)
        self.assertEqual(ranks, list(range(len(ArtifactLifetime))))

    def test_outlives_is_strict_and_covers_is_not(self) -> None:
        self.assertTrue(ArtifactLifetime.DURABLE.outlives(ArtifactLifetime.SESSION))
        self.assertFalse(ArtifactLifetime.SESSION.outlives(ArtifactLifetime.SESSION))
        self.assertTrue(ArtifactLifetime.SESSION.covers(ArtifactLifetime.SESSION))

    def test_a_narrower_lifetime_does_not_cover_a_wider_requirement(self) -> None:
        self.assertFalse(ArtifactLifetime.TURN.covers(ArtifactLifetime.SESSION))
        self.assertFalse(ArtifactLifetime.SESSION.covers(ArtifactLifetime.DURABLE))

    def test_a_wider_lifetime_covers_a_narrower_requirement(self) -> None:
        self.assertTrue(ArtifactLifetime.DURABLE.covers(ArtifactLifetime.TURN))
        self.assertTrue(ArtifactLifetime.SESSION.covers(ArtifactLifetime.TURN))


class ArtifactReferenceTests(unittest.TestCase):
    def test_a_reference_must_state_a_lifetime(self) -> None:
        # No default on the shared core: the dimensions choose a default suited to
        # their own contract, but the core never lets the question go unanswered.
        field_names = {f.name for f in dataclasses.fields(ArtifactReference)}
        self.assertIn("lifetime", field_names)
        lifetime_field = next(
            f for f in dataclasses.fields(ArtifactReference) if f.name == "lifetime"
        )
        self.assertIs(lifetime_field.default, dataclasses.MISSING)

    def test_empty_identity_locator_or_media_type_is_rejected(self) -> None:
        for field in ("artifact_id", "locator", "media_type"):
            values = {
                "artifact_id": "a",
                "locator": "s3://bucket/key",
                "media_type": "text/plain",
                "lifetime": ArtifactLifetime.SESSION,
            }
            values[field] = "   "
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    ArtifactReference(**values)

    def test_a_lifetime_that_is_not_a_lifetime_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ArtifactReference(
                artifact_id="a",
                locator="s3://bucket/key",
                media_type="text/plain",
                lifetime="forever",  # type: ignore[arg-type]
            )

    def test_covers_delegates_to_the_lifetime(self) -> None:
        reference = ArtifactReference(
            artifact_id="a",
            locator="s3://bucket/key",
            media_type="text/plain",
            lifetime=ArtifactLifetime.SESSION,
        )
        self.assertTrue(reference.covers(ArtifactLifetime.TURN))
        self.assertFalse(reference.covers(ArtifactLifetime.DURABLE))


class ToolArtifactBridgeTests(unittest.TestCase):
    def _reference(self, **overrides: object) -> ToolArtifactReference:
        values: dict[str, object] = {
            "artifact_id": "tool-1",
            "locator": "s3://bucket/tool-1",
            "media_type": "application/json",
            "original_characters": 4096,
        }
        values.update(overrides)
        return ToolArtifactReference(**values)  # type: ignore[arg-type]

    def test_an_unstated_lifetime_means_the_narrowest_one(self) -> None:
        # The safety argument: assuming too long a life yields a dangling locator,
        # assuming too short a life yields a needless copy. Silence takes the
        # survivable error.
        self.assertEqual(self._reference().lifetime, ArtifactLifetime.TURN)

    def test_it_projects_onto_the_shared_core(self) -> None:
        projected = self._reference(lifetime=ArtifactLifetime.DURABLE).as_reference()
        self.assertEqual(
            projected,
            ArtifactReference(
                artifact_id="tool-1",
                locator="s3://bucket/tool-1",
                media_type="application/json",
                lifetime=ArtifactLifetime.DURABLE,
            ),
        )

    def test_the_projection_carries_the_declared_lifetime_not_the_default(
        self,
    ) -> None:
        # Guards the bridge against hardcoding a lifetime, which would make every
        # projected reference agree and the comparison worthless.
        for lifetime in ArtifactLifetime:
            with self.subTest(lifetime=lifetime):
                self.assertEqual(
                    self._reference(lifetime=lifetime).as_reference().lifetime,
                    lifetime,
                )

    def test_a_lifetime_that_is_not_a_lifetime_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._reference(lifetime="forever")

    def test_the_size_field_stays_with_the_dimension(self) -> None:
        # `original_characters` is a tool-result concern. Promoting it would force
        # compaction artifacts to invent a character count they do not have.
        self.assertNotIn(
            "original_characters",
            {f.name for f in dataclasses.fields(ArtifactReference)},
        )


class CompactionArtifactBridgeTests(unittest.TestCase):
    def _artifact(self, **overrides: object) -> CompactionArtifact:
        values: dict[str, object] = {
            "artifact_id": "compaction-1",
            "kind": "transcript",
            "locator": "file:///var/history/compaction-1",
        }
        values.update(overrides)
        return CompactionArtifact(**values)  # type: ignore[arg-type]

    def test_it_defaults_to_session_because_the_contract_promises_reloadable(
        self,
    ) -> None:
        # Deliberately *not* TURN. `compact` promises offloaded material remains
        # reloadable, so a turn-scoped compaction artifact would contradict the
        # obligation the same dimension already carries.
        self.assertEqual(self._artifact().lifetime, ArtifactLifetime.SESSION)

    def test_a_turn_scoped_compaction_artifact_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._artifact(lifetime=ArtifactLifetime.TURN)

    def test_a_durable_compaction_artifact_is_allowed(self) -> None:
        # `save_session` makes the replacement durable; the floor is SESSION, not
        # an equality.
        self.assertEqual(
            self._artifact(lifetime=ArtifactLifetime.DURABLE).lifetime,
            ArtifactLifetime.DURABLE,
        )

    def test_an_empty_locator_is_rejected(self) -> None:
        # Previously accepted: this record had no __post_init__ at all, so an
        # unusable reference survived until something tried to reload it.
        with self.assertRaises(ValueError):
            self._artifact(locator="")

    def test_an_empty_identity_or_kind_is_rejected(self) -> None:
        for field in ("artifact_id", "kind", "media_type"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self._artifact(**{field: "  "})

    def test_it_projects_onto_the_shared_core(self) -> None:
        projected = self._artifact(media_type="text/markdown").as_reference()
        self.assertEqual(
            projected,
            ArtifactReference(
                artifact_id="compaction-1",
                locator="file:///var/history/compaction-1",
                media_type="text/markdown",
                lifetime=ArtifactLifetime.SESSION,
            ),
        )

    def test_kind_and_media_type_are_separate_axes(self) -> None:
        # `kind` says why the material was offloaded; `media_type` says how to read
        # it. Collapsing them would make one of the two unexpressible.
        artifact = self._artifact(kind="summary-source", media_type="text/markdown")
        self.assertEqual(artifact.kind, "summary-source")
        self.assertEqual(artifact.as_reference().media_type, "text/markdown")

    def test_an_unstated_media_type_is_the_registered_unknown_default(self) -> None:
        self.assertEqual(self._artifact().media_type, "application/octet-stream")

    def test_lineage_stays_with_the_dimension(self) -> None:
        # `source_entry_ids` is compaction's own; a tool artifact has no entries.
        self.assertNotIn(
            "source_entry_ids",
            {f.name for f in dataclasses.fields(ArtifactReference)},
        )


class SharedCoreTests(unittest.TestCase):
    """Drift guards: derived from the records, not from a list kept in step by hand."""

    def test_both_records_project_to_the_same_type(self) -> None:
        tool = ToolArtifactReference(
            artifact_id="a",
            locator="s3://bucket/a",
            media_type="text/plain",
            original_characters=1,
            lifetime=ArtifactLifetime.SESSION,
        )
        compaction = CompactionArtifact(
            artifact_id="a",
            kind="transcript",
            locator="s3://bucket/a",
            media_type="text/plain",
        )
        self.assertEqual(tool.as_reference(), compaction.as_reference())

    def test_every_core_field_is_supplied_by_both_records(self) -> None:
        core = {f.name for f in dataclasses.fields(ArtifactReference)}
        for record in (ToolArtifactReference, CompactionArtifact):
            names = {f.name for f in dataclasses.fields(record)}
            with self.subTest(record=record.__name__):
                self.assertTrue(
                    core <= names,
                    f"{record.__name__} cannot fill the shared core: "
                    f"missing {sorted(core - names)}",
                )

    def test_the_bridge_is_named_the_same_on_both(self) -> None:
        for record in (ToolArtifactReference, CompactionArtifact):
            with self.subTest(record=record.__name__):
                self.assertTrue(callable(getattr(record, "as_reference", None)))


if __name__ == "__main__":
    unittest.main()
