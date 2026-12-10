"""Federation — the harness calls out, and it picks the peer.

A federation capability crosses a process boundary to a system the harness
selects. What crosses that boundary is narrow: a name, arguments, and a
result. Substitution seams cannot be expressed this way, because they would
have to send the loop's live history and token state across instead.

That limit is why ``subagent_delegation`` is scoped to fresh children. A task
and a result cross the boundary; the parent's conversation prefix does not.
Fork-shaped delegation would be history transfer, so it is a known exclusion
rather than an oversight — admitting it would widen this paragraph, and this
paragraph has three inheritors.
"""

from __future__ import annotations

from harness_sdk.federation.subagent_delegation import SubagentDelegationProvider
from harness_sdk.federation.tool_ecosystem import ToolEcosystemProvider

__all__ = ["SubagentDelegationProvider", "ToolEcosystemProvider"]
