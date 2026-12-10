"""Addressing a capability served by another process, and saying how to authenticate to it.

Deliberately shared rather than per-dimension.

``federation.tool_ecosystem`` defined both of these first, for MCP servers. When
``substitution.memory_management`` needed to address a memory service it very nearly
defined a third endpoint record and a thinner auth record beside them — which would have
made this package's answer to "how do you name a remote thing" depend on which dimension
was asking. That is how a vocabulary fragments: not by decision, but by each dimension
solving the same problem locally because the existing answer lived somewhere that looked
specific to another concern.

The credential *lifecycle* -- :class:`RemoteAuthReason`, :class:`RemoteAuthRequest`,
:class:`RemoteAuthState`, :class:`RemoteAuthHeaders` -- was hoisted later, for the same
reason and on stronger evidence. ``substitution.model_selection`` picks a deployment and
returns a route to it, and had **no credential operation at all**: it selected a model
it could not authenticate to. The vocabulary to fix that already existed, in a package
named for tool federation, where nothing about model selection would look for it. A
concern that two unrelated dimensions both need is not either dimension's property.

So they are hoisted here, and ``federation.tool_ecosystem`` keeps its own names as thin
specialisations. **Nothing about being remote is dimension-specific.** A URL, an id to
name it by, a protocol token, and a credential story are the same four things regardless
of what is being served over them.

This module is also where a reader learns that remote serving exists at all. No Protocol
in this package carries a URL — a capability contract states what an implementation must
*do*, and a local implementation must not be made to carry an endpoint it never reads.
The consequence is that remote serving is invisible from the Protocols, which is correct
but unhelpful, and one shared module is a better answer to that than a sentence in six
docstrings.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

__all__ = [
    "AUTH_NONE",
    "RemoteAuthHeaders",
    "RemoteAuthReason",
    "RemoteAuthRequest",
    "RemoteAuthState",
    "RemoteAuthTarget",
    "RemoteEndpoint",
]

#: The default and the honest one. An endpoint with no credential story says so rather
#: than leaving ``auth_type`` empty and letting each transport guess.
AUTH_NONE = "none"


def _require_non_empty(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_optional_non_empty(value: object, name: str) -> None:
    if value is None:
        return
    _require_non_empty(value, name)


@dataclass(frozen=True)
class RemoteEndpoint:
    """One remote capability provider, addressed.

    ``protocol`` has no default here on purpose. ``RemoteToolEndpoint`` defaults it to
    ``"mcp"`` because that dimension federates exactly one protocol; a dimension with no
    such obvious default should be made to name one, because the token is what tells a
    reader — and a service author — which wire contract is being spoken. A silent default
    at this level would let two dimensions pick incompatible bytes and both look correct.

    **No credential member, and that is deliberate.** Auth is its own concern with its own
    lifecycle, which is why it is :class:`RemoteAuthTarget` and not three more fields
    here. It also keeps this record safe to log: it appears in resolution diagnostics and
    error messages, and a token on it would leak into all of them.
    """

    endpoint_id: str
    url: str
    protocol: str

    def __post_init__(self) -> None:
        # `type(self).__name__` rather than a literal so a specialisation's validation
        # error names the class the caller actually constructed.
        where = type(self).__name__
        _require_non_empty(self.endpoint_id, f"{where}.endpoint_id")
        _require_non_empty(self.url, f"{where}.url")
        _require_non_empty(self.protocol, f"{where}.protocol")


@dataclass(frozen=True)
class RemoteAuthTarget:
    """How to authenticate to one endpoint.

    Defined for MCP federation and general in shape: an endpoint id, a scheme, and the
    several places a credential can come from. ``auth_type`` defaults to :data:`AUTH_NONE`
    so an unauthenticated endpoint is *stated* rather than implied — a deployment reading
    ``auth_type="none"`` knows the question was answered, where a missing target only says
    nobody looked.
    """

    endpoint_id: str
    auth_type: str = AUTH_NONE
    configured_token: str = ""
    api_key_header_name: str = ""
    credential_alias: str = ""
    grant_type: str = ""

    def __post_init__(self) -> None:
        where = type(self).__name__
        _require_non_empty(self.endpoint_id, f"{where}.endpoint_id")
        _require_non_empty(self.auth_type, f"{where}.auth_type")


class RemoteAuthReason(StrEnum):
    """Why a credential is being resolved.

    Two values, not one, because "resolve" and "refresh" are the same operation with
    different starting states. Splitting them into separate operations makes every
    caller write the branch, and makes continuity across a retry the caller's problem.
    """

    INITIAL = "initial"
    REFRESH = "refresh"


@dataclass(frozen=True)
class RemoteAuthRequest:
    """One credential resolution, initial or refresh."""

    target: RemoteAuthTarget
    reason: RemoteAuthReason
    current_token: str = ""


@dataclass(frozen=True)
class RemoteAuthState:
    """The resolved credential, and what the caller must do if it is not usable.

    ``requires_login`` with a ``login_url`` is a real outcome and not an error: an
    interactive credential that has expired cannot be resolved without a human, and a
    contract that only admits success or exception forces that case to be an exception,
    which callers then retry.
    """

    token: str = ""
    requires_login: bool = False
    login_url: str | None = None
    api_key_header_name: str | None = None
    changed: bool = False
    credential_checked: bool = False

    def __post_init__(self) -> None:
        _require_optional_non_empty(self.login_url, "RemoteAuthState.login_url")
        _require_optional_non_empty(
            self.api_key_header_name, "RemoteAuthState.api_key_header_name"
        )


@dataclass(frozen=True)
class RemoteAuthHeaders:
    """Resolved auth projected into transport headers.

    Projection only. Building headers selects no endpoint, refreshes no credential and
    performs no I/O -- which is why it is a separate record from the state it is built
    from, and why building them twice must give the same answer.
    """

    values: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name, value in self.values.items():
            _require_non_empty(name, "RemoteAuthHeaders header name")
            if not isinstance(value, str):
                raise ValueError("RemoteAuthHeaders values must be strings")
