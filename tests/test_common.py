"""Unit tests for shared host-composition infrastructure."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime, timedelta

from harness_sdk.common.clock import (
    Clock,
    FixedClock,
    SystemClock,
    system_clock,
    to_ms,
)
from harness_sdk.common.host_services import HostServices
from harness_sdk.common.provenance import MigratedFrom, digest_symbols, extract_symbols
from harness_sdk.common.session_store import SessionConflict, SessionStore, StoredRevision
from harness_sdk.substitution.memory_management.models import JsonValue, SnapshotDurability


class _MemoryStore:
    async def read(self, key: str) -> StoredRevision | None:
        del key
        return None

    async def write(
        self,
        key: str,
        payload: Mapping[str, JsonValue],
        *,
        durability: SnapshotDurability,
        expected_revision: str | None,
    ) -> tuple[StoredRevision, bool]:
        del key, expected_revision
        return StoredRevision("revision-1", payload, durability), True


class ClockTests(unittest.TestCase):
    def test_the_system_clock_is_aware_and_utc(self) -> None:
        moment = system_clock().now()
        self.assertIsNotNone(moment.tzinfo)
        self.assertEqual(moment.utcoffset(), timedelta(0))

    def test_both_implementations_satisfy_the_protocol(self) -> None:
        for clock in (SystemClock(), FixedClock()):
            with self.subTest(clock=type(clock).__name__):
                self.assertIsInstance(clock, Clock)

    def test_a_fixed_clock_gives_one_instant_in_both_forms(self) -> None:
        clock = FixedClock(datetime(2026, 8, 17, 12, 34, 56, 789000, tzinfo=UTC))
        self.assertEqual(clock.now_ms(), to_ms(clock.now()))

    def test_to_ms_truncates_rather_than_rounds(self) -> None:
        moment = datetime(2026, 1, 1, 0, 0, 0, 999_999, tzinfo=UTC)
        millis = to_ms(moment)
        self.assertEqual(millis, int(moment.timestamp() * 1000))
        self.assertLessEqual(millis / 1000, moment.timestamp())

    def test_to_ms_refuses_a_naive_datetime(self) -> None:
        with self.assertRaisesRegex(ValueError, "naive"):
            to_ms(datetime(2026, 1, 1))

    def test_a_fixed_clock_refuses_a_naive_datetime(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            FixedClock(datetime(2026, 1, 1))

    def test_a_fixed_clock_does_not_move_on_its_own(self) -> None:
        clock = FixedClock()
        self.assertEqual(clock.now(), clock.now())

    def test_advance_moves_forward_and_refuses_backwards(self) -> None:
        clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
        clock.advance(timedelta(seconds=90))
        self.assertEqual(clock.now(), datetime(2026, 1, 1, 0, 1, 30, tzinfo=UTC))
        with self.assertRaisesRegex(ValueError, "does not move backwards"):
            clock.advance(timedelta(seconds=-1))

    def test_system_clock_is_a_new_instance_each_time(self) -> None:
        self.assertIsNot(system_clock(), system_clock())


class SessionStoreTests(unittest.TestCase):
    def test_structural_implementation_satisfies_the_protocol(self) -> None:
        self.assertIsInstance(_MemoryStore(), SessionStore)

    def test_stored_revision_is_frozen_slotted_and_complete(self) -> None:
        revision = StoredRevision(
            revision="revision-1",
            payload={"answer": 42},
            durability=SnapshotDurability.DURABLE,
            saved_at_ms=123,
        )
        self.assertEqual(
            [field.name for field in fields(StoredRevision)],
            ["revision", "payload", "durability", "saved_at_ms"],
        )
        self.assertFalse(hasattr(revision, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            revision.revision = "revision-2"

    def test_session_conflict_is_a_typed_failure(self) -> None:
        with self.assertRaises(SessionConflict):
            raise SessionConflict("stale revision")


class ProvenanceTests(unittest.TestCase):
    def test_record_defaults_are_frozen_and_slotted(self) -> None:
        record = MigratedFrom(
            source_path="module.py",
            source_commit="c" * 40,
            symbols=("target",),
            source_digest="d" * 64,
        )
        self.assertEqual(record.cut, ())
        self.assertEqual(record.fixed, ())
        self.assertEqual(record.added, ())
        self.assertIsNone(record.retired_at)
        self.assertFalse(hasattr(record, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            record.source_path = "other.py"

    def test_extract_symbols_includes_decorators_and_every_binding(self) -> None:
        source = """\
@decorate
def target() -> int:
    return 1

target = wrap(target)
other = 2
"""
        self.assertEqual(
            extract_symbols(source, ("target",)),
            "@decorate\ndef target() -> int:\n    return 1\ntarget = wrap(target)",
        )

    def test_extract_symbols_rejects_nested_only_matches(self) -> None:
        source = """\
def outer() -> None:
    def target() -> None:
        pass
"""
        with self.assertRaisesRegex(LookupError, "target"):
            extract_symbols(source, ("target",), origin="module.py")

    def test_digest_normalises_trailing_whitespace_and_blank_lines(self) -> None:
        self.assertEqual(
            digest_symbols("VALUE = 1   \n\n", ("VALUE",)),
            digest_symbols("VALUE = 1\n", ("VALUE",)),
        )


class HostServicesTests(unittest.TestCase):
    def test_surface_is_exactly_store_and_clock(self) -> None:
        self.assertEqual([field.name for field in fields(HostServices)], ["store", "clock"])

    def test_services_preserve_injected_objects_and_are_frozen_and_slotted(self) -> None:
        store = _MemoryStore()
        clock = FixedClock()
        services = HostServices(store=store, clock=clock)
        self.assertIs(services.store, store)
        self.assertIs(services.clock, clock)
        self.assertFalse(hasattr(services, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            services.clock = SystemClock()


if __name__ == "__main__":
    unittest.main()
