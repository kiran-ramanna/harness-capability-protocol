"""Binding decisions: the four verdicts, their payloads, and how they combine.

``SPEC.md`` §3. A decision is exactly one of allow, deny, rewrite or defer, and its payload
is checked when it is constructed ([D-1]): only a rewrite carries a replacement, only a
deny carries a public message, and only a defer carries ``retry_after_ms`` or an approval
request. :func:`combine` applies the precedence of [D-5].
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from harness_sdk.common.failure import ProviderFault
from harness_sdk.common.resolution import Dimension
from harness_sdk.federation.tool_ecosystem import ToolApprovalRequest
from harness_sdk.substitution.control_safety import ContentArtifact

#: What the model or user is shown for a deny that carries no public message of its own.
#: It names no rule, provider or internal reason ([D-6]).
GENERIC_DENY_MESSAGE = "This step was not allowed by policy."

_REASON_CODE = re.compile(r"[a-z][a-z0-9_.:-]{0,79}\Z")


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


class DecisionKind(StrEnum):
    """The four decisions of ``SPEC.md`` §3."""

    ALLOW = "allow"
    DENY = "deny"
    REWRITE = "rewrite"
    DEFER = "defer"


_PRECEDENCE = {
    DecisionKind.DENY: 3,
    DecisionKind.DEFER: 2,
    DecisionKind.REWRITE: 1,
    DecisionKind.ALLOW: 0,
}


@dataclass(frozen=True, slots=True)
class Decision:
    """One resolved verdict with exactly the payload its kind allows ([D-1]).

    ``replacement`` is the full replacement input of a rewrite ([D-2]): a read-only
    argument mapping at ``before_tool`` or a :class:`ContentArtifact` at the content
    points. ``internal_reason`` is for the record only and is never delivered ([D-6]).
    """

    kind: DecisionKind
    reason_code: str
    replacement: object = None
    public_message: str | None = None
    internal_reason: str | None = None
    retry_after_ms: int | None = None
    approval_request: ToolApprovalRequest | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, DecisionKind):
            raise ValueError("Decision.kind must be a DecisionKind")
        code: object = self.reason_code
        if not isinstance(code, str) or _REASON_CODE.match(code) is None:
            raise ValueError("Decision.reason_code must be a short lower-case token")
        if (self.kind is DecisionKind.REWRITE) != (self.replacement is not None):
            raise ValueError("a replacement is carried by a rewrite and by nothing else")
        if self.kind is DecisionKind.DENY:
            if self.public_message is None:
                object.__setattr__(self, "public_message", GENERIC_DENY_MESSAGE)
            elif not _is_text(self.public_message):
                raise ValueError("Decision.public_message must be non-empty text")
        elif self.public_message is not None:
            raise ValueError("only a deny carries a public message")
        if self.kind is not DecisionKind.DEFER and (
            self.retry_after_ms is not None or self.approval_request is not None
        ):
            raise ValueError("only a defer carries retry_after_ms or an approval request")
        retry: object = self.retry_after_ms
        if retry is not None and (type(retry) is not int or retry < 0):
            raise ValueError("Decision.retry_after_ms must be a non-negative integer")

    @classmethod
    def allow(cls, reason_code: str = "allowed") -> Decision:
        return cls(DecisionKind.ALLOW, reason_code)

    @classmethod
    def deny(
        cls,
        reason_code: str,
        *,
        public_message: str | None = None,
        internal_reason: str | None = None,
    ) -> Decision:
        return cls(
            DecisionKind.DENY,
            reason_code,
            public_message=public_message,
            internal_reason=internal_reason,
        )

    @classmethod
    def rewrite(cls, replacement: object, reason_code: str = "rewritten") -> Decision:
        return cls(DecisionKind.REWRITE, reason_code, replacement=replacement)

    @classmethod
    def defer(
        cls,
        reason_code: str = "deferred",
        *,
        retry_after_ms: int | None = None,
        approval_request: ToolApprovalRequest | None = None,
    ) -> Decision:
        return cls(
            DecisionKind.DEFER,
            reason_code,
            retry_after_ms=retry_after_ms,
            approval_request=approval_request,
        )

    @property
    def proceeds(self) -> bool:
        """Whether the harness may go on: true for allow and rewrite only ([P-1])."""
        return self.kind in (DecisionKind.ALLOW, DecisionKind.REWRITE)


def _replacement_key(replacement: object) -> object:
    # Two rewrites to the same content are one rewrite, whatever artifact id each
    # source minted for it.
    if isinstance(replacement, ContentArtifact):
        return (replacement.text, replacement.message)
    return replacement


def combine(decisions: Iterable[Decision]) -> Decision:
    """Combine the decisions of several sources on one event ([D-5]).

    Precedence is deny > defer > rewrite > allow. Two rewrites with different
    replacements resolve to deny, since delivering either would silently drop the other.
    No decisions at all is an allow.
    """
    ordered = tuple(decisions)
    if not ordered:
        return Decision.allow()
    top = max(_PRECEDENCE[decision.kind] for decision in ordered)
    winners = [decision for decision in ordered if _PRECEDENCE[decision.kind] == top]
    first = winners[0]
    if first.kind is DecisionKind.REWRITE:
        expected = _replacement_key(first.replacement)
        if any(_replacement_key(other.replacement) != expected for other in winners[1:]):
            return Decision.deny(
                "conflicting_rewrites",
                internal_reason="two sources rewrote the same event differently",
            )
    return first


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    """A provider that raised, answered with something invalid, or missed its deadline.

    ``SPEC.md`` §4. ``source`` is the dimension whose provider failed and ``operation``
    the call that failed; ``detail`` is for the record and never delivered.
    """

    source: Dimension
    operation: str
    fault: ProviderFault
    detail: str = ""

    @property
    def reason_code(self) -> str:
        return f"provider_{self.fault.value}"


__all__ = [
    "GENERIC_DENY_MESSAGE",
    "Decision",
    "DecisionKind",
    "ProviderFailure",
    "combine",
]
