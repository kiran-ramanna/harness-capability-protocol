"""Conformance: durable, non-conversational key-value storage.

The obligations under test are `O1`-`O10` in
``harness_sdk.substitution.durable_storage.protocol``. Two of them carry most of the
weight and neither is obvious from the method list:

* **O1** -- an opened unit reads as *empty*, never as *absent*. If a caller had to tell
  those apart, every reader would grow the same branch and they would not agree.
* **O5** -- each call is atomic and durable on resolution, and calls are **not** ordered
  against one another. Implementers read "durable" and infer "serialized". A caller
  relying on the inference gets a race that appears only under load.

The reference adapter below is an in-memory backend written to the contract. It is not a
useful store -- it is the smallest thing that can be held to every clause, so that the
red cases in ``noncompliant_durable_storage`` have something to diverge from by exactly
one rule each.
"""

# mypy: disable-error-code="arg-type,attr-defined,misc,no-any-return,no-redef"

from __future__ import annotations

import asyncio
import inspect
import unittest
from typing import Any

from harness_sdk.common.dimensions import Dimension, capability_for
from harness_sdk.common.operations import operation_set
from harness_sdk.substitution.durable_storage import (
    CAPABILITY_DURABLE_STORAGE,
    UNIT_NAME_PATTERN,
    DurableStorageProvider,
    GlobalSlotProvider,
    StorageError,
    StorageFailure,
    StorageSnapshot,
    StorageUnitDescriptor,
    journal_entries,
    journal_key,
)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class ReferenceStorageAdapter:
    """An in-memory backend written to every clause of the contract."""

    def __init__(self) -> None:
        self._media: dict[str, dict[str, Any]] = {}
        self._open: dict[str, StorageUnitDescriptor] = {}
        self._corrupt: set[str] = set()

    # -- helpers the red cases override one at a time -------------------------

    def _stamp(self, descriptor: StorageUnitDescriptor) -> None:
        """O2: refuse a medium stamped with a different version."""
        medium = self._media.get(descriptor.name)
        if medium is not None and medium["version"] != descriptor.version:
            raise StorageError(
                StorageFailure.VERSION_MISMATCH,
                f"medium holds v{medium['version']}, descriptor is v{descriptor.version}",
            )

    def _guard_reopen(self, descriptor: StorageUnitDescriptor) -> None:
        """O4: refuse a second live handle to one medium."""
        if any(d.name == descriptor.name for d in self._open.values()):
            raise StorageError(StorageFailure.ALREADY_OPEN, descriptor.name)

    def _guard_open_handle(self, handle: str) -> StorageUnitDescriptor:
        """O9: refuse any call after close."""
        descriptor = self._open.get(handle)
        if descriptor is None:
            raise StorageError(StorageFailure.CLOSED, handle)
        return descriptor

    def _guard_table(self, descriptor: StorageUnitDescriptor, table: str) -> None:
        """O8: refuse a write to an undeclared table."""
        if not descriptor.declares_table(table):
            raise StorageError(StorageFailure.UNDECLARED_TABLE, table)

    # -- contract ------------------------------------------------------------

    async def open_unit(self, descriptor: StorageUnitDescriptor) -> str:
        if descriptor.name in self._corrupt:
            raise StorageError(StorageFailure.MALFORMED_MEDIUM, descriptor.name)
        self._stamp(descriptor)
        self._guard_reopen(descriptor)
        # O1: materialization may defer, but the empty shape must read immediately.
        self._media.setdefault(
            descriptor.name,
            {"version": descriptor.version, "tables": {}, "global": None},
        )
        handle = f"{descriptor.name}#{len(self._open)}"
        self._open[handle] = descriptor
        return handle

    async def load_all(self, handle: str) -> StorageSnapshot:
        descriptor = self._guard_open_handle(handle)
        medium = self._media[descriptor.name]
        return StorageSnapshot(
            tables={t: dict(r) for t, r in medium["tables"].items()},
            global_value=medium["global"],
        )

    async def put_record(self, handle: str, table: str, key: str, value: Any) -> None:
        descriptor = self._guard_open_handle(handle)
        self._guard_table(descriptor, table)
        self._media[descriptor.name]["tables"].setdefault(table, {})[key] = value

    async def delete_record(self, handle: str, table: str, key: str) -> None:
        descriptor = self._guard_open_handle(handle)
        self._guard_table(descriptor, table)
        # O9: idempotent -- the caller's intent is that the key not be present.
        self._media[descriptor.name]["tables"].get(table, {}).pop(key, None)

    async def close_unit(self, handle: str) -> None:
        # O9: idempotent, so no guard here.
        self._open.pop(handle, None)

    async def set_global(self, handle: str, value: Any) -> None:
        descriptor = self._guard_open_handle(handle)
        if not descriptor.has_global:
            raise StorageError(StorageFailure.GLOBAL_NOT_DECLARED, descriptor.name)
        self._media[descriptor.name]["global"] = value


SETTINGS = StorageUnitDescriptor(
    name="settings",
    version=1,
    tables=("documents", "overrides"),
    has_global=True,
)
JOBS = StorageUnitDescriptor(name="jobs", version=3, tables=("records",))


class DescriptorTests(unittest.TestCase):
    def test_names_are_constrained_to_what_is_safe_unescaped(self) -> None:
        for bad in ("Settings", "1settings", "set-tings", "set tings", "", "set.tings"):
            with self.subTest(name=bad):
                with self.assertRaises(ValueError):
                    StorageUnitDescriptor(name=bad, version=1)

    def test_table_names_are_constrained_the_same_way(self) -> None:
        with self.assertRaises(ValueError):
            StorageUnitDescriptor(name="settings", version=1, tables=("Docs",))

    def test_a_repeated_table_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            StorageUnitDescriptor(name="s", version=1, tables=("a", "a"))

    def test_version_must_be_a_non_negative_int(self) -> None:
        for bad in (-1, 1.0, "1", True):
            with self.subTest(version=bad):
                with self.assertRaises(ValueError):
                    StorageUnitDescriptor(name="s", version=bad)

    def test_zero_is_a_valid_version(self) -> None:
        # A store's first format is not required to be numbered 1.
        self.assertEqual(StorageUnitDescriptor(name="s", version=0).version, 0)

    def test_has_global_must_be_an_actual_bool(self) -> None:
        # The descriptor is the sole authority on whether a unit has a global slot,
        # and `StorageSnapshot.global_value` is deliberately ambiguous between "never
        # written" and "no such slot" *because* the descriptor answers it. A truthy
        # non-bool would make that authority quietly unreliable, so it is refused --
        # the same strictness `version` applies when it rejects `True`.
        for bad in (1, 0, "yes", None, [], object()):
            with self.subTest(has_global=repr(bad)):
                with self.assertRaises(ValueError):
                    StorageUnitDescriptor(name="s", version=1, has_global=bad)

    def test_the_name_pattern_is_anchored(self) -> None:
        # A pattern matched with `search` rather than `fullmatch` would admit
        # "../evil" on the strength of the "evil" part.
        self.assertIsNone(UNIT_NAME_PATTERN.fullmatch("../evil"))
        self.assertIsNone(UNIT_NAME_PATTERN.fullmatch("ok/../evil"))

    def test_declares_table_answers_only_for_declared_names(self) -> None:
        self.assertTrue(SETTINGS.declares_table("documents"))
        self.assertFalse(SETTINGS.declares_table("secrets"))


class SnapshotTests(unittest.TestCase):
    def test_an_absent_table_reads_as_empty(self) -> None:
        self.assertEqual(StorageSnapshot().records("nothing"), {})

    def test_records_returns_what_was_stored(self) -> None:
        snapshot = StorageSnapshot(tables={"documents": {"a": 1}})
        self.assertEqual(snapshot.records("documents"), {"a": 1})

    def test_an_unwritten_global_is_none(self) -> None:
        self.assertIsNone(StorageSnapshot().global_value)


class RegistrationTests(unittest.TestCase):
    def test_the_dimension_has_its_own_capability_value(self) -> None:
        # Not an extension of `memory`: a harness may serve conversation state
        # completely and still have nowhere to put a settings document.
        self.assertEqual(
            capability_for(Dimension.DURABLE_STORAGE), CAPABILITY_DURABLE_STORAGE
        )
        self.assertNotEqual(
            capability_for(Dimension.DURABLE_STORAGE),
            capability_for(Dimension.MEMORY_MANAGEMENT),
        )

    def test_every_core_operation_is_on_the_core_protocol(self) -> None:
        core = operation_set(Dimension.DURABLE_STORAGE).core
        for name in core:
            with self.subTest(operation=name):
                self.assertTrue(hasattr(DurableStorageProvider, name))

    def test_the_global_slot_is_an_extension_not_core(self) -> None:
        ops = operation_set(Dimension.DURABLE_STORAGE)
        self.assertNotIn("set_global", ops.core)
        self.assertEqual(ops.extensions["global_slot"], frozenset({"set_global"}))

    def test_the_reference_adapter_satisfies_both_protocols(self) -> None:
        adapter = ReferenceStorageAdapter()
        self.assertIsInstance(adapter, DurableStorageProvider)
        self.assertIsInstance(adapter, GlobalSlotProvider)


class ContractTests(unittest.TestCase):
    #: Rebound by `DiscriminationTests` to run this same suite against a red case.
    adapter_class: type = ReferenceStorageAdapter

    def setUp(self) -> None:
        self.adapter = self.adapter_class()

    def _open(self, descriptor: StorageUnitDescriptor = SETTINGS) -> str:
        return run(self.adapter.open_unit(descriptor))

    # O1
    def test_a_new_unit_reads_as_empty_not_absent(self) -> None:
        snapshot = run(self.adapter.load_all(self._open()))
        self.assertEqual(snapshot.records("documents"), {})
        self.assertIsNone(snapshot.global_value)

    def test_an_empty_unit_and_an_emptied_unit_read_alike(self) -> None:
        # The point of O1: a reader cannot tell "never written" from "written and
        # cleared", and must not need to.
        handle = self._open()
        run(self.adapter.put_record(handle, "documents", "a", 1))
        run(self.adapter.delete_record(handle, "documents", "a"))
        self.assertEqual(run(self.adapter.load_all(handle)).records("documents"), {})

    # O2
    def test_a_version_mismatch_is_refused_not_reconciled(self) -> None:
        run(self.adapter.close_unit(self._open()))
        with self.assertRaises(StorageError) as caught:
            run(self.adapter.open_unit(StorageUnitDescriptor(name="settings", version=2)))
        self.assertEqual(caught.exception.reason, StorageFailure.VERSION_MISMATCH)

    def test_a_version_mismatch_does_not_destroy_the_stored_data(self) -> None:
        handle = self._open()
        run(self.adapter.put_record(handle, "documents", "a", "keep me"))
        run(self.adapter.close_unit(handle))
        with self.assertRaises(StorageError):
            run(self.adapter.open_unit(StorageUnitDescriptor(name="settings", version=9)))
        reopened = self._open()
        self.assertEqual(
            run(self.adapter.load_all(reopened)).records("documents"), {"a": "keep me"}
        )

    # O3
    def test_a_malformed_medium_is_distinct_from_a_version_mismatch(self) -> None:
        self.adapter._corrupt.add("settings")
        with self.assertRaises(StorageError) as caught:
            self._open()
        self.assertEqual(caught.exception.reason, StorageFailure.MALFORMED_MEDIUM)

    # O4
    def test_opening_the_same_unit_twice_is_refused(self) -> None:
        self._open()
        with self.assertRaises(StorageError) as caught:
            self._open()
        self.assertEqual(caught.exception.reason, StorageFailure.ALREADY_OPEN)

    def test_reopening_after_close_is_allowed(self) -> None:
        run(self.adapter.close_unit(self._open()))
        self.assertIsNotNone(self._open())

    # O5
    def test_a_resolved_write_survives_reopening(self) -> None:
        handle = self._open()
        run(self.adapter.put_record(handle, "documents", "a", {"x": 1}))
        run(self.adapter.close_unit(handle))
        self.assertEqual(
            run(self.adapter.load_all(self._open())).records("documents"),
            {"a": {"x": 1}},
        )

    def test_a_put_overwrites_an_existing_key(self) -> None:
        handle = self._open()
        run(self.adapter.put_record(handle, "documents", "a", 1))
        run(self.adapter.put_record(handle, "documents", "a", 2))
        self.assertEqual(run(self.adapter.load_all(handle)).records("documents"), {"a": 2})

    def test_a_snapshot_does_not_alias_the_store(self) -> None:
        # O5's atomicity is unprovable if a reader can mutate the medium by holding
        # onto what it read.
        #
        # `StorageSnapshot.tables` is typed `Mapping`, and the repo's convention for
        # mapping fields is to validate rather than copy (`RemoteAuthHeaders`,
        # `OperationSet`, and five others all do this), so the record itself does not
        # defend against aliasing. That leaves the obligation on the provider, which
        # is also where the observed backend contract puts it -- so it is tested here.
        #
        # A provider that returns a genuinely read-only mapping raises instead of
        # mutating, and is equally conforming. Both routes are accepted; what is
        # asserted is that the store did not move.
        handle = self._open()
        run(self.adapter.put_record(handle, "documents", "a", 1))
        snapshot = run(self.adapter.load_all(handle))
        for target in (snapshot.tables, snapshot.tables.get("documents", {})):
            try:
                target.clear()  # type: ignore[attr-defined]
            except (AttributeError, TypeError):
                pass  # read-only mapping: aliasing is impossible by construction
        self.assertEqual(
            run(self.adapter.load_all(handle)).records("documents"),
            {"a": 1},
            "a caller mutated the store by holding onto what load_all returned",
        )

    # O6 / O7
    def test_values_are_opaque(self) -> None:
        handle = self._open()
        for value in (None, True, 0, -1.5, "s", {"nested": {"deep": [1]}}, ()):
            with self.subTest(value=repr(value)):
                run(self.adapter.put_record(handle, "documents", "k", value))
                stored = run(self.adapter.load_all(handle)).records("documents")["k"]
                self.assertEqual(stored, value)

    def test_any_string_is_a_valid_record_key(self) -> None:
        # O7. Keys never reach file paths; a backend that maps them onto file names
        # and rejects these is not conforming.
        handle = self._open()
        for key in ("a/b", "../etc/passwd", "Uppercase", " ", "x" * 300, "unicode-☃", ""):
            with self.subTest(key=key):
                run(self.adapter.put_record(handle, "documents", key, 1))
                self.assertIn(key, run(self.adapter.load_all(handle)).records("documents"))

    # O8
    def test_a_write_to_an_undeclared_table_is_refused(self) -> None:
        handle = self._open()
        with self.assertRaises(StorageError) as caught:
            run(self.adapter.put_record(handle, "secrets", "k", 1))
        self.assertEqual(caught.exception.reason, StorageFailure.UNDECLARED_TABLE)

    def test_a_delete_from_an_undeclared_table_is_refused(self) -> None:
        handle = self._open()
        with self.assertRaises(StorageError) as caught:
            run(self.adapter.delete_record(handle, "secrets", "k"))
        self.assertEqual(caught.exception.reason, StorageFailure.UNDECLARED_TABLE)

    # O9
    def test_deleting_a_missing_key_is_a_no_op(self) -> None:
        handle = self._open()
        run(self.adapter.delete_record(handle, "documents", "never-there"))

    def test_calls_after_close_are_refused(self) -> None:
        handle = self._open()
        run(self.adapter.close_unit(handle))
        for call in (
            lambda: self.adapter.load_all(handle),
            lambda: self.adapter.put_record(handle, "documents", "a", 1),
            lambda: self.adapter.delete_record(handle, "documents", "a"),
        ):
            with self.subTest(call=call):
                with self.assertRaises(StorageError) as caught:
                    run(call())
                self.assertEqual(caught.exception.reason, StorageFailure.CLOSED)

    def test_closing_twice_is_a_no_op(self) -> None:
        handle = self._open()
        run(self.adapter.close_unit(handle))
        run(self.adapter.close_unit(handle))

    # global slot extension
    def test_the_global_slot_round_trips(self) -> None:
        handle = self._open()
        run(self.adapter.set_global(handle, {"theme": "dark"}))
        self.assertEqual(run(self.adapter.load_all(handle)).global_value, {"theme": "dark"})

    def test_a_global_write_to_a_unit_without_one_is_refused(self) -> None:
        handle = self._open(JOBS)
        with self.assertRaises(StorageError) as caught:
            run(self.adapter.set_global(handle, 1))
        self.assertEqual(caught.exception.reason, StorageFailure.GLOBAL_NOT_DECLARED)

    def test_units_do_not_share_a_medium(self) -> None:
        settings = self._open()
        jobs = self._open(JOBS)
        run(self.adapter.put_record(settings, "documents", "a", "settings"))
        run(self.adapter.put_record(jobs, "records", "a", "jobs"))
        self.assertEqual(run(self.adapter.load_all(jobs)).records("records"), {"a": "jobs"})
        self.assertEqual(
            run(self.adapter.load_all(settings)).records("documents"), {"a": "settings"}
        )


class FailureVocabularyTests(unittest.TestCase):
    def test_every_failure_reason_is_distinguishable(self) -> None:
        # The reason a caller can act on. Collapsing these into one opaque error
        # turns "restore from backup" and "fix your code" into the same retry loop.
        self.assertEqual(len({f.value for f in StorageFailure}), len(StorageFailure))

    def test_the_error_carries_its_reason(self) -> None:
        error = StorageError(StorageFailure.CLOSED, "handle-1")
        self.assertEqual(error.reason, StorageFailure.CLOSED)
        self.assertIn("handle-1", str(error))

    def test_the_error_is_readable_without_a_detail(self) -> None:
        self.assertEqual(str(StorageError(StorageFailure.CLOSED)), "closed")


class RecoveryJournalTests(unittest.TestCase):
    """O10: a journal carries its order in its keys, so replay order survives a reopen."""

    def setUp(self) -> None:
        self.adapter = ReferenceStorageAdapter()

    def _open(self) -> str:
        return run(self.adapter.open_unit(SETTINGS))

    def test_journal_keys_sort_in_sequence_order(self) -> None:
        self.assertLess(journal_key(9), journal_key(10))
        self.assertEqual(
            sorted(journal_key(n) for n in (10, 2, 100)),
            [journal_key(n) for n in (2, 10, 100)],
        )

    def test_an_invalid_sequence_is_refused(self) -> None:
        for bad in (-1, 10**20, True, 1.0):
            with self.subTest(sequence=bad), self.assertRaises(ValueError):
                journal_key(bad)  # type: ignore[arg-type]

    def test_entries_written_out_of_order_replay_in_order_after_reopen(self) -> None:
        handle = self._open()
        for sequence in (3, 1, 10, 2):
            run(
                self.adapter.put_record(
                    handle, "documents", journal_key(sequence), {"step": sequence}
                )
            )
        run(self.adapter.close_unit(handle))
        snapshot = run(self.adapter.load_all(self._open()))
        self.assertEqual(
            journal_entries(snapshot, "documents"),
            tuple((n, {"step": n}) for n in (1, 2, 3, 10)),
        )

    def test_replaying_an_entry_twice_is_idempotent(self) -> None:
        handle = self._open()
        for _ in range(2):
            run(self.adapter.put_record(handle, "documents", journal_key(1), "once"))
        snapshot = run(self.adapter.load_all(handle))
        self.assertEqual(journal_entries(snapshot, "documents"), ((1, "once"),))

    def test_a_table_holding_a_non_journal_key_is_refused(self) -> None:
        handle = self._open()
        run(self.adapter.put_record(handle, "documents", journal_key(1), "a"))
        run(self.adapter.put_record(handle, "documents", "not-a-sequence", "b"))
        with self.assertRaises(ValueError):
            journal_entries(run(self.adapter.load_all(handle)), "documents")


class DiscriminationTests(unittest.TestCase):
    """Every red case must fail exactly the obligations it declares."""

    def _failures(self, adapter_class: type) -> set[str]:
        """Which obligations `adapter_class` breaks, by test-method name.

        A generated subclass rather than monkey-patching `setUp`: patching leaves the
        shared class mutated if an assertion raises mid-loop, and a red case would
        then leak into the next one's results.

        Failures *and* errors both count as breaking the obligation here -- unlike the
        CI red-case gate, where the distinction is load-bearing. An adapter that
        raises where the contract says return is breaking the contract; what must not
        happen is a red case being credited for a rule it did not touch, and that is
        what the exact-blast-radius assertion below is for.
        """
        bound = type(
            f"ContractTests_{adapter_class.__name__}",
            (ContractTests,),
            {"adapter_class": adapter_class},
        )
        result = unittest.TestResult()
        unittest.TestLoader().loadTestsFromTestCase(bound).run(result)
        names: set[str] = set()
        for case, _ in result.failures + result.errors:
            # A failing subTest reports a `_SubTest`, whose parent holds the name.
            parent = getattr(case, "test_case", case)
            names.add(parent._testMethodName)
        return names

    def test_the_reference_adapter_passes_every_obligation(self) -> None:
        self.assertEqual(self._failures(ReferenceStorageAdapter), set())

    def _assert_catches(self, case: type) -> None:
        declared = case.violates  # type: ignore[attr-defined]
        self.assertTrue(declared, f"{case.__name__} declares no violated obligation")
        self.assertEqual(
            self._failures(case),
            set(declared),
            f"{case.__name__}'s blast radius changed: it must fail exactly the "
            "obligations it names, no more and no fewer",
        )

    # Each red case is named by its own test rather than looped over, so that a
    # regression reports *which* rule stopped being enforced, and so that
    # `test_red_case_modules` can see every exported adapter is still asserted on.
    def test_a_silent_version_migration_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            MigratesOnVersionMismatch,
        )

        self._assert_catches(MigratesOnVersionMismatch)

    def test_reporting_a_new_unit_as_absent_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            ReportsNewUnitsAsAbsent,
        )

        self._assert_catches(ReportsNewUnitsAsAbsent)

    def test_a_second_concurrent_handle_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            AllowsConcurrentHandles,
        )

        self._assert_catches(AllowsConcurrentHandles)

    def test_accepting_an_undeclared_table_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            AcceptsUndeclaredTables,
        )

        self._assert_catches(AcceptsUndeclaredTables)

    def test_rejecting_an_awkward_record_key_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            RejectsAwkwardKeys,
        )

        self._assert_catches(RejectsAwkwardKeys)

    def test_erroring_on_an_absent_delete_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            ErrorsOnMissingDelete,
        )

        self._assert_catches(ErrorsOnMissingDelete)

    def test_an_undeclared_global_write_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            SilentlyAcceptsUndeclaredGlobal,
        )

        self._assert_catches(SilentlyAcceptsUndeclaredGlobal)

    def test_leaking_the_store_through_a_snapshot_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_durable_storage import (
            LeaksTheStoreThroughSnapshots,
        )

        self._assert_catches(LeaksTheStoreThroughSnapshots)

    def test_every_exported_red_case_is_covered_above(self) -> None:
        """Adding a red case without a test above must fail, not pass quietly.

        The named tests are the real assertions; this one only stops the list from
        silently falling behind `noncompliant_durable_storage.__all__`.
        """
        from harness_sdk.conformance import noncompliant_durable_storage as red

        source = inspect.getsource(type(self))
        missing = [name for name in red.__all__ if name not in source]
        self.assertEqual(
            missing,
            [],
            "exported red case(s) with no named test in DiscriminationTests",
        )


if __name__ == "__main__":
    unittest.main()
