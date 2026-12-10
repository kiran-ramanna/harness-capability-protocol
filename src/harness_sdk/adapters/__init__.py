"""Harness adapters: bind a third-party agent harness to HCP through its own hooks.

One adapter SDK serves every harness:

* :mod:`.events` maps each harness's native tool-hook payload to one neutral event;
* :mod:`.service` decides those events with a :class:`~harness_sdk.binding.Binding`
  and serves the decisions over loopback HTTP (``POST /v1/hook``);
* :mod:`.client` is the fail-closed client side of that service;
* :mod:`.guard` builds the default binding (the reference command guard and recorder);
* :mod:`.shim` is the OpenAI-compatible wire shim at the model-call boundary;
* :mod:`.installer` downloads a pinned harness, checks its hash, and places an adapter.

Each harness has a subpackage (:mod:`.openclaw`, :mod:`.hermes`, :mod:`.codex`) with its
pin, its installer and the plugin or hook it installs, shipped as package data. The
plugin and hook sources are self-contained: they run inside the harness and import
nothing from this package.
"""

from __future__ import annotations

from harness_sdk.adapters.client import decide
from harness_sdk.adapters.events import CallStatus, EventError, Phase, ToolEvent, map_event
from harness_sdk.adapters.guard import CommandGuardTools, make_binding
from harness_sdk.adapters.service import DecisionServer, DecisionService
from harness_sdk.adapters.shim import WireShim, http_upstream

__all__ = [
    "CallStatus",
    "CommandGuardTools",
    "DecisionServer",
    "DecisionService",
    "EventError",
    "Phase",
    "ToolEvent",
    "WireShim",
    "decide",
    "http_upstream",
    "make_binding",
    "map_event",
]
