"""Host-owned services supplied to plugin provider factories.

This object lives in ``harness_sdk.common`` so default and origin-derived plugins use one
composition seam.
A plugin's ``create(services: HostServices)`` receives exactly these services, nothing more.
"""

from __future__ import annotations

from dataclasses import dataclass

from harness_sdk.common.clock import Clock
from harness_sdk.common.session_store import SessionStore

__all__ = ["HostServices"]


@dataclass(frozen=True, slots=True)
class HostServices:
    """The complete host-owned service surface for a plugin factory.

    A plugin's ``create(services: HostServices)`` receives exactly this, nothing more.
    """

    store: SessionStore
    clock: Clock
