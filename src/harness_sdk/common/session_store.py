"""Host-owned persistence seam shared by the standalone memory defaults."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Mapping

    from harness_sdk.substitution.memory_management.models import (
        JsonValue,
        SnapshotDurability,
    )

__all__ = ["SessionConflict", "SessionStore", "StoredRevision"]


class SessionConflict(Exception):
    """A compare-and-set write did not find the expected revision."""


@dataclass(frozen=True, slots=True)
class StoredRevision:
    """One committed, opaque session envelope."""

    revision: str
    payload: Mapping[str, JsonValue]
    durability: SnapshotDurability
    saved_at_ms: int | None = None


@runtime_checkable
class SessionStore(Protocol):
    """A revisioned key/envelope backend with atomic compare-and-set writes."""

    async def read(self, key: str) -> StoredRevision | None:
        """Return the current envelope, or ``None`` when the key is absent."""

        ...

    async def write(
        self,
        key: str,
        payload: Mapping[str, JsonValue],
        *,
        durability: SnapshotDurability,
        expected_revision: str | None,
    ) -> tuple[StoredRevision, bool]:
        """Commit an envelope and report whether the key was newly created."""

        ...
