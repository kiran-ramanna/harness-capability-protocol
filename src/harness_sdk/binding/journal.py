"""The binding's recovery journal over a ``durable_storage`` unit.

``SPEC.md`` §6. One unit per session holds one append-only table. Each side-effecting tool
call gets an ``intent`` entry before it runs and an ``outcome`` entry after it returns
([J-3]); a side effect that was confirmed not to have happened gets a ``resolution``
entry. Keys come from ``journal_key`` and entries are read back with ``journal_entries``
([J-1], [J-4]). Entries carry identifiers and statuses only, never arguments or results.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

from harness_sdk.federation.tool_ecosystem import ToolCall
from harness_sdk.substitution.durable_storage import (
    JsonValue,
    StorageSnapshot,
    StorageUnitDescriptor,
    journal_entries,
)

JOURNAL_TABLE = "journal"
JOURNAL_VERSION = 1

INTENT = "intent"
OUTCOME = "outcome"
RESOLUTION = "resolution"

#: The resolution status for an effect the provider confirmed did not happen ([J-7]).
NOT_RUN = "not_run"


def journal_unit(session_id: str) -> StorageUnitDescriptor:
    """The storage unit holding the journal of ``session_id``.

    The name is derived from a digest so that any session id yields a valid unit name.
    """
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]
    return StorageUnitDescriptor(
        name=f"journal_{digest}", version=JOURNAL_VERSION, tables=(JOURNAL_TABLE,)
    )


def intent_entry(call: ToolCall) -> dict[str, JsonValue]:
    return {
        "kind": INTENT,
        "invocation_id": call.invocation_id,
        "tool_id": call.tool_id,
        "tool_name": call.tool_name,
        "catalog_revision": call.catalog_revision,
    }


def outcome_entry(invocation_id: str, status: str) -> dict[str, JsonValue]:
    return {"kind": OUTCOME, "invocation_id": invocation_id, "status": status}


def resolution_entry(invocation_id: str, status: str = NOT_RUN) -> dict[str, JsonValue]:
    return {"kind": RESOLUTION, "invocation_id": invocation_id, "status": status}


@dataclass(slots=True)
class JournalState:
    """What a replayed journal says about each invocation, in sequence order."""

    next_sequence: int = 0
    intents: dict[str, Mapping[str, JsonValue]] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    resolutions: dict[str, str] = field(default_factory=dict)

    @property
    def pending(self) -> tuple[str, ...]:
        """Invocations with an intent and neither an outcome nor a resolution."""
        return tuple(
            invocation
            for invocation in self.intents
            if invocation not in self.outcomes and invocation not in self.resolutions
        )

    def may_run(self, invocation_id: str) -> bool:
        """Whether a call with this id may run: never journaled, or confirmed not run."""
        if invocation_id not in self.intents:
            return True
        return self.resolutions.get(invocation_id) == NOT_RUN and (
            invocation_id not in self.outcomes
        )

    def apply(self, sequence: int, entry: JsonValue) -> None:
        if not isinstance(entry, Mapping):
            raise ValueError(f"journal entry {sequence} is not an object")
        kind = entry.get("kind")
        invocation = entry.get("invocation_id")
        if not isinstance(invocation, str) or not invocation:
            raise ValueError(f"journal entry {sequence} names no invocation")
        if kind == INTENT:
            # A resolved call that is proposed again starts a fresh attempt.
            self.intents[invocation] = dict(entry)
            self.resolutions.pop(invocation, None)
        elif kind in (OUTCOME, RESOLUTION):
            status = entry.get("status")
            if not isinstance(status, str) or not status:
                raise ValueError(f"journal entry {sequence} carries no status")
            target = self.outcomes if kind == OUTCOME else self.resolutions
            target[invocation] = status
        else:
            raise ValueError(f"journal entry {sequence} has an unknown kind")
        self.next_sequence = max(self.next_sequence, sequence + 1)


def replay(snapshot: StorageSnapshot) -> JournalState:
    """Replay a journal snapshot in ascending sequence order ([J-4]).

    A table holding a key that is not a journal key, or an entry the binding did not
    write, is refused rather than skipped ([J-6]).
    """
    state = JournalState()
    for sequence, entry in journal_entries(snapshot, JOURNAL_TABLE):
        state.apply(sequence, entry)
    return state


__all__ = [
    "INTENT",
    "JOURNAL_TABLE",
    "JOURNAL_VERSION",
    "NOT_RUN",
    "OUTCOME",
    "RESOLUTION",
    "JournalState",
    "intent_entry",
    "journal_unit",
    "outcome_entry",
    "replay",
    "resolution_entry",
]
