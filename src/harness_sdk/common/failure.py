"""Declared failure semantics: what a binding does when a provider errors or times out.

Hook systems disagree on this, and the disagreement is a safety property rather than a
detail. Some fail open on every hook error, some fail closed on errors but open on
timeouts, and some fail closed on both. A provider that does not *declare* which it
expects leaves the answer to whichever harness happens to host it, so the same policy
can block in one harness and silently allow in another.

The rule here is one sentence: **a provider failure is a deny unless the provider
declared otherwise for that kind of failure.** The declaration is per fault, because the
surveyed hook systems treat errors and timeouts separately, and a single switch could not
express the common "errors closed, timeouts open" configuration.

A provider declares its policy by exposing a ``failure_policy`` attribute holding a
:class:`FailurePolicy`. A provider that declares nothing gets the default, which is
fail-closed for both faults. That default is why the attribute can be added to an existing
provider without changing its behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class FailureMode(StrEnum):
    """How a binding resolves a provider failure at one intervention point."""

    #: Treat the failure as a deny. The default.
    FAIL_CLOSED = "fail_closed"
    #: Treat the failure as an allow of the unmodified input. Only when declared.
    FAIL_OPEN = "fail_open"


class ProviderFault(StrEnum):
    """The kind of provider failure being resolved."""

    #: The provider raised, crashed, or returned something that is not a valid decision.
    ERROR = "error"
    #: The provider did not answer within the declared or host-imposed deadline.
    TIMEOUT = "timeout"


DEFAULT_FAILURE_MODE = FailureMode.FAIL_CLOSED


@dataclass(frozen=True, slots=True)
class FailurePolicy:
    """A provider's declared failure semantics, one mode per fault.

    ``timeout_ms`` is the deadline the provider asks the binding to enforce. ``None`` means
    the provider names no deadline and the host's own applies; it does not mean "wait
    forever".
    """

    on_error: FailureMode = DEFAULT_FAILURE_MODE
    on_timeout: FailureMode = DEFAULT_FAILURE_MODE
    timeout_ms: int | None = None

    def __post_init__(self) -> None:
        for name in ("on_error", "on_timeout"):
            if not isinstance(getattr(self, name), FailureMode):
                raise ValueError(f"FailurePolicy.{name} must be a FailureMode")
        timeout: object = self.timeout_ms
        if timeout is not None and (type(timeout) is not int or timeout <= 0):
            raise ValueError("FailurePolicy.timeout_ms must be a positive integer or None")

    def mode_for(self, fault: ProviderFault) -> FailureMode:
        """The declared mode for ``fault``."""
        if fault is ProviderFault.ERROR:
            return self.on_error
        if fault is ProviderFault.TIMEOUT:
            return self.on_timeout
        raise ValueError(f"unknown provider fault {fault!r}")

    @property
    def fails_open(self) -> bool:
        """Whether any fault is declared fail-open."""
        return FailureMode.FAIL_OPEN in (self.on_error, self.on_timeout)


#: The policy that applies to a provider declaring none.
DEFAULT_FAILURE_POLICY = FailurePolicy()


def declared_failure_policy(provider: object) -> FailurePolicy:
    """The failure policy ``provider`` declares, or the fail-closed default.

    A ``failure_policy`` attribute holding anything other than a :class:`FailurePolicy` is
    refused rather than ignored. Ignoring it would silently replace what the provider
    meant to declare with the default, and the provider would never find out.
    """
    declared = getattr(provider, "failure_policy", None)
    if declared is None:
        return DEFAULT_FAILURE_POLICY
    if not isinstance(declared, FailurePolicy):
        raise TypeError(
            f"provider.failure_policy must be a FailurePolicy, got {type(declared).__name__}"
        )
    return declared


__all__ = [
    "DEFAULT_FAILURE_MODE",
    "DEFAULT_FAILURE_POLICY",
    "FailureMode",
    "FailurePolicy",
    "ProviderFault",
    "declared_failure_policy",
]
