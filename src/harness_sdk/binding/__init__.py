"""The binding: how a harness delivers events to capability providers.

Implements ``SPEC.md`` §2 to §6 without any harness-specific code. An adapter turns
harness hooks into the events of :mod:`harness_sdk.binding.events` and acts on the
:class:`Outcome` each returns:

* :class:`Binding` resolves providers through a ``PluginResolver``, calls them under their
  declared failure semantics, combines decisions, delivers them in enforce or shadow
  mode, journals side effects, and records every event;
* :class:`Decision` and :func:`combine` are the four decisions and their precedence (§3);
* :mod:`harness_sdk.binding.journal` is the recovery journal over ``durable_storage`` (§6).
"""

from __future__ import annotations

from harness_sdk.binding.decisions import (
    GENERIC_DENY_MESSAGE,
    Decision,
    DecisionKind,
    ProviderFailure,
    combine,
)
from harness_sdk.binding.events import (
    SPEC_VERSION,
    AfterModel,
    AfterTool,
    BeforeModel,
    BeforeTool,
    ConfirmNotRun,
    Event,
    Mode,
    Point,
    SessionResume,
    SessionStart,
)
from harness_sdk.binding.runtime import (
    DEFAULT_DIMENSIONS,
    DEFAULT_TIMEOUT_MS,
    Binding,
    Outcome,
    ProviderFactory,
    ToolRun,
)

__all__ = [
    "DEFAULT_DIMENSIONS",
    "DEFAULT_TIMEOUT_MS",
    "GENERIC_DENY_MESSAGE",
    "SPEC_VERSION",
    "AfterModel",
    "AfterTool",
    "BeforeModel",
    "BeforeTool",
    "Binding",
    "ConfirmNotRun",
    "Decision",
    "DecisionKind",
    "Event",
    "Mode",
    "Outcome",
    "Point",
    "ProviderFactory",
    "ProviderFailure",
    "SessionResume",
    "SessionStart",
    "ToolRun",
    "combine",
]
