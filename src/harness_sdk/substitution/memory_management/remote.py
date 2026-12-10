"""A memory provider that lives behind an API, built on the **unchanged** contract.

:class:`RemoteMemoryProvider` implements ``MemoryManagementProvider`` and
``MemoryRecallProvider`` exactly as published. It is an ordinary provider that happens
to reach its state over a wire, which is the whole reason
:mod:`~harness_sdk.substitution.memory_management.http_binding` could be written without moving
a single line of ``protocol.py`` — see that module's docstring for the classification
argument and for the second-harness evidence, including what that evidence does *not*
support.

WHY THE TRANSPORT IS INJECTED AND NOT IMPLEMENTED
--------------------------------------------------
``pyproject.toml`` declares ``dependencies = []``, and this is a contracts package. A
concrete HTTP client here would put socket handling, TLS policy, retry behaviour, proxy
configuration and a timeout story into a library whose job is to describe obligations —
and it would do so in the one place every consumer is forced to take. :class:`MemoryTransport`
is therefore a ``Protocol`` the caller satisfies: a harness plugs in ``urllib``, ``httpx``,
an in-process loopback, or a recorded double, and nothing here learns which.

That seam is also what makes the conformance argument real rather than circular. The
published suite is bound to this class in ``conformance/test_memory_wire.py`` over a
loopback transport, so the *contract's own* obligations are checked across a genuine
encode/decode boundary — not against a mock that returns whatever the test wanted.

FAILURE MAPPING, WHICH IS THE PART A REMOTE PROVIDER GETS WRONG
----------------------------------------------------------------
A transport failure must never become an empty success. That is the dimension's rule and
it is *easier* to break here than in-process, because a dropped connection and an absent
session both arrive as "no data". Each operation therefore raises the failure the
contract names for it, with the transport's own exception chained:

* ``load_session`` → :class:`MemoryWireError` (a ``MemoryManagementError``). Deliberately
  **not** an empty ``SessionLoadResult``: absence is a fact about the store, and a
  provider that reported an unreachable service as a fresh session would hand the caller
  a brand-new conversation and lose the real one.
* ``save_session`` → ``SessionPersistenceError``. Its own definition — "the provider
  could not achieve the requested snapshot durability" — is precisely what an
  unreachable service means, so this is the contract's own word rather than an
  approximation of it.
* ``load_user_profile`` / ``search_memory`` → ``RecallError``, which ``protocol.py``
  names by hand for exactly this: "Backend failure raises ``RecallError`` rather than
  returning an indistinguishable empty value."

DECLARES FOUR OPERATIONS, NOT SEVEN
------------------------------------
:data:`RemoteMemoryProvider.SUPPORTED_OPERATIONS` is the core plus ``recall``.
``compaction``, ``retention`` and ``learnings`` have no route in the binding, so this
class does not implement them and must not be declared as providing them. The constant
is published so a harness builds its ``PluginDescriptor.supported_operations`` *from the
implementation* rather than by retyping a list that then drifts away from it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable

from harness_sdk.common.remote import RemoteEndpoint
from harness_sdk.common.resolution import InterfaceVersion
from harness_sdk.substitution.memory_management.http_binding import (
    WIRE_VERSION,
    MemoryServiceCapabilities,
    MemoryWireError,
    decode_capabilities,
    decode_memory_search_request,
    decode_memory_search_result,
    decode_session_load_request,
    decode_session_load_result,
    decode_session_save_request,
    decode_session_save_result,
    decode_user_profile_request,
    decode_user_profile_result,
    encode_error,
    encode_memory_search_request,
    encode_memory_search_result,
    encode_session_load_request,
    encode_session_load_result,
    encode_session_save_request,
    encode_session_save_result,
    encode_user_profile_request,
    encode_user_profile_result,
    raise_for_error,
    route_for,
)
from harness_sdk.substitution.memory_management.models import (
    MemoryManagementError,
    MemorySearchRequest,
    MemorySearchResult,
    RecallError,
    SessionLoadRequest,
    SessionLoadResult,
    SessionPersistenceError,
    SessionSaveRequest,
    SessionSaveResult,
    UserProfileRequest,
    UserProfileResult,
)
from harness_sdk.substitution.memory_management.protocol import CONTRACT_VERSION

__all__ = [
    "IncompatibleMemoryService",
    "MemoryServiceEndpoint",
    "MemoryTransport",
    "RemoteMemoryProvider",
    "check_compatibility",
    "describe",
    "discover",
    "dispatch",
    "supported_operations",
]

#: The protocol token a service speaks. Named after the binding rather than after HTTP,
#: because the binding — not the transport — is what two processes must agree on;
#: ``RemoteToolEndpoint.protocol`` is ``"mcp"`` for the same reason and not ``"http"``.
_WIRE_PROTOCOL: Final = "harness-memory-wire/1"


@dataclass(frozen=True)
class MemoryServiceEndpoint(RemoteEndpoint):
    """One memory service, addressed. See :class:`~harness_sdk.common.remote.RemoteEndpoint`.

    Adds this binding's protocol token and nothing else. An earlier draft declared the
    three members again here, with a docstring explaining that duplicating
    ``RemoteAuthTarget`` "would be authoring a shape rather than deriving one" — which was
    the right principle applied to the wrong record, since the endpoint was being
    duplicated in the very sentence that argued against duplication. Both now come from
    ``common.remote``, so a second dimension going remote finds one vocabulary rather than
    one per dimension.

    Auth is :class:`~harness_sdk.common.remote.RemoteAuthTarget`, kept separate for the
    reason that record gives: this one appears in resolution diagnostics and error
    messages, and a token on it would leak into all of them. **This binding does not yet
    transmit credentials** — a transport that needs a header supplies it itself, and see
    :class:`MemoryTransport` for what that means for a deployment.
    """

    protocol: str = _WIRE_PROTOCOL


@runtime_checkable
class MemoryTransport(Protocol):
    """Carries one encoded request to a memory service and returns its decoded payload.

    One method, and it is the whole seam. ``operation`` is the contract's own operation
    name — the caller resolves it to a path with
    :func:`~harness_sdk.substitution.memory_management.http_binding.route_for` or serves it some
    other way entirely, because a transport that is not HTTP has no paths.

    An implementation raises whatever its mechanism raises; the provider below is what
    turns that into the contract's own failure type. Keeping the mapping there rather
    than here means every transport gets it right without knowing the contract.
    """

    async def call(
        self,
        endpoint: MemoryServiceEndpoint,
        operation: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Send ``payload`` for ``operation`` and return the service's JSON response.

        The response is returned as parsed data, error payloads included — a transport
        does not decide whether a response is a failure. That is the codec's job, and
        splitting it here would mean every transport re-implementing the error mapping.
        """
        ...

    async def fetch_capabilities(
        self, endpoint: MemoryServiceEndpoint
    ) -> Mapping[str, Any]:
        """Return the service's raw capabilities payload.

        A second method rather than ``call(endpoint, "capabilities", {})`` because
        capabilities is *not* an operation: no Protocol declares it, no descriptor may list
        it, and :func:`~...http_binding.route_for` deliberately cannot resolve it. Passing
        it through the operation seam would put a non-operation into the one namespace
        whose meaning is "operations", and the first transport to forward that string to
        ``route_for`` would get a ``KeyError`` for a request that is perfectly valid.
        """
        ...


class RemoteMemoryProvider:
    """``MemoryManagementProvider`` + ``MemoryRecallProvider``, served over a transport.

    One instance serves one endpoint. Stateless beyond that: nothing is cached, because
    ``load_session`` is required to return *fresh* state from one coherent revision and a
    cache in front of it would be the "combining independent reads into an apparently
    atomic snapshot" the contract rules out.
    """

    #: Core plus ``recall``. See the module docstring: read from here when building a
    #: descriptor, so the declaration cannot drift from the implementation.
    SUPPORTED_OPERATIONS: Final[frozenset[str]] = frozenset(
        {"load_session", "save_session", "load_user_profile", "search_memory"}
    )

    __slots__ = ("_endpoint", "_transport")

    def __init__(self, endpoint: MemoryServiceEndpoint, transport: MemoryTransport) -> None:
        self._endpoint = endpoint
        self._transport = transport

    @property
    def endpoint(self) -> MemoryServiceEndpoint:
        """The service this provider speaks to. Read-only, and safe to log."""
        return self._endpoint

    async def _exchange(
        self,
        operation: str,
        payload: Mapping[str, Any],
        failure: type[MemoryManagementError],
    ) -> Mapping[str, Any]:
        """One round trip, with the transport's failure mapped to ``failure``.

        ``route_for`` is called here rather than inside the transport so that an
        operation this binding does not carry fails *before* a request is sent, with a
        message naming the binding, instead of as a 404 from a service that was never
        asked to implement it.
        """
        route_for(operation)
        try:
            response = await self._transport.call(self._endpoint, operation, payload)
        except MemoryManagementError:
            # A transport that already speaks the dimension's failure vocabulary is
            # trusted; re-wrapping would bury a precise SessionConflictError inside a
            # generic persistence error and lose the caller's ability to retry.
            raise
        except Exception as error:
            raise failure(
                f"memory service {self._endpoint.endpoint_id!r} at {self._endpoint.url!r} "
                f"could not serve {operation!r}: {error}"
            ) from error
        # Before decoding anything: an error payload is a failure even when it is
        # shaped like a result, and checking after decoding would let a service's error
        # response be read as an empty success.
        raise_for_error(response)
        return response

    async def load_session(self, request: SessionLoadRequest) -> SessionLoadResult:
        response = await self._exchange(
            "load_session", encode_session_load_request(request), MemoryWireError
        )
        return decode_session_load_result(response)

    async def save_session(self, request: SessionSaveRequest) -> SessionSaveResult:
        response = await self._exchange(
            "save_session", encode_session_save_request(request), SessionPersistenceError
        )
        return decode_session_save_result(response)

    async def load_user_profile(self, request: UserProfileRequest) -> UserProfileResult:
        response = await self._exchange(
            "load_user_profile", encode_user_profile_request(request), RecallError
        )
        return decode_user_profile_result(response)

    async def search_memory(self, request: MemorySearchRequest) -> MemorySearchResult:
        response = await self._exchange(
            "search_memory", encode_memory_search_request(request), RecallError
        )
        return decode_memory_search_result(response)


# ---------------------------------------------------------------------------
# The other end of the same binding
# ---------------------------------------------------------------------------
#
# A binding with only a client half is half a contract. Without :func:`dispatch` every
# service author decodes the request themselves, and the first one to read
# `expected_revision` with a `.get(..., "")` instead of `.get(...)` ships a store that
# silently accepts stale writes — a conformance failure invisible from the client, which
# sees a perfectly well-formed success. Publishing the server half means the two ends are
# generated from one source and cannot disagree about the bytes.


class IncompatibleMemoryService(Exception):
    """A service answered, and what it answered cannot be spoken to.

    Raised at *discovery*, not at call time, and that placement is the point. The
    alternative -- registering anything that responds and finding out on the first
    ``save_session`` -- converts a startup misconfiguration into a runtime data-loss
    incident, because by then a turn is in flight and a user is waiting.
    """


def check_compatibility(
    capabilities: MemoryServiceCapabilities,
    *,
    host_contract_version: InterfaceVersion = CONTRACT_VERSION,
    host_wire_version: int = WIRE_VERSION,
) -> None:
    """Raise :class:`IncompatibleMemoryService` unless this process can speak to it.

    Two independent versions, checked separately because they fail differently:

    ``wire_version`` is the envelope. A mismatch means the bytes themselves are shaped
    differently, so nothing further can be read -- including, notably, the rest of the
    capabilities payload, which is why the envelope is checked first.

    ``interface_version`` is the contract. Delegated to
    :meth:`InterfaceVersion.is_compatible_with`, which requires an equal major and a minor
    no greater than the host's, and which fails closed on anything it does not understand.

    Both messages name **both** numbers. "Incompatible memory service" sends an operator to
    read code; "service speaks wire version 2, this harness speaks 1" sends them to the
    deployment that is behind.
    """
    if capabilities.wire_version != host_wire_version:
        raise IncompatibleMemoryService(
            f"service speaks wire version {capabilities.wire_version}, "
            f"this harness speaks {host_wire_version}"
        )
    if not capabilities.interface_version.is_compatible_with(host_contract_version):
        raise IncompatibleMemoryService(
            "service implements memory-management contract "
            f"{capabilities.interface_version.major}.{capabilities.interface_version.minor}, "
            f"this harness implements {host_contract_version.major}.{host_contract_version.minor}"
        )


async def discover(
    transport: MemoryTransport,
    endpoint: MemoryServiceEndpoint,
    *,
    check: bool = True,
) -> MemoryServiceCapabilities:
    """Ask a service what it implements, and refuse it if this process cannot speak to it.

    The counterpart to :func:`describe`. Checking by default is deliberate: an opt-in check
    is a check that some caller will not opt into, and the failure it catches is silent
    until it is expensive. Pass ``check=False`` only to *report* on a service you have
    already decided not to register -- a diagnostic command, say.
    """
    capabilities = decode_capabilities(await transport.fetch_capabilities(endpoint))
    if check:
        check_compatibility(capabilities)
    return capabilities


def describe(provider: object) -> MemoryServiceCapabilities:
    """What a service serving ``provider`` should answer at :data:`CAPABILITIES_ROUTE`.

    Derived, not declared. ``operations`` comes from :func:`supported_operations`, which
    asks the provider what it implements rather than reading a list somebody typed, so a
    service cannot advertise an operation it does not serve. That is the same
    "declare only what you implement" rule the harness holds itself to, and there is no
    reason a service gets to be looser about it just because it is on the other side of a
    socket.

    ``interface_version`` is this package's, because the service is serving *this* published
    contract. A service pinning an older ``harness_sdk`` therefore reports the older number
    and a harness on a newer one can decline it — which is the entire point, and is
    impossible when the harness fabricates the number locally.
    """
    return MemoryServiceCapabilities(
        wire_version=WIRE_VERSION,
        interface_version=CONTRACT_VERSION,
        operations=supported_operations(provider),
    )


async def dispatch(
    provider: object,
    operation: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Decode ``payload``, run ``operation`` on ``provider``, and encode what comes back.

    This is what a memory *service* is: everything else it needs is a socket. The
    provider it wraps is an ordinary implementation of the published Protocol — an
    in-memory dict, a database, or another ``RemoteMemoryProvider`` pointing further
    along — and it never learns it is being served over a wire.

    **Typed failures are returned, not raised.** A ``MemoryManagementError`` from the
    provider becomes an error payload (:func:`~...wire.encode_error`) which the client's
    :func:`~...wire.raise_for_error` turns back into the same exception type. That is the
    whole reason a remote ``SessionConflictError`` is still a ``SessionConflictError`` in
    the caller's process, and it is why a service built on this does not need to invent
    an HTTP status vocabulary to stay conformant.

    Anything that is *not* a ``MemoryManagementError`` propagates. A ``TypeError`` in the
    service's own code is a bug in the service, not a memory failure, and dressing it up
    as one would tell the caller its session state is at fault when it is not.

    ``operation`` is rejected here when the binding does not carry it, so a service
    cannot accidentally expose ``compact`` through a route this package never published.
    """
    method = getattr(provider, operation, None)
    if operation not in RemoteMemoryProvider.SUPPORTED_OPERATIONS or method is None:
        raise MemoryWireError(
            f"{operation!r} is not an operation this binding serves; it carries "
            + ", ".join(sorted(RemoteMemoryProvider.SUPPORTED_OPERATIONS))
        )
    try:
        if operation == "load_session":
            return encode_session_load_result(
                await method(decode_session_load_request(payload))
            )
        if operation == "save_session":
            return encode_session_save_result(
                await method(decode_session_save_request(payload))
            )
        if operation == "load_user_profile":
            return encode_user_profile_result(
                await method(decode_user_profile_request(payload))
            )
        return encode_memory_search_result(
            await method(decode_memory_search_request(payload))
        )
    except MemoryManagementError as error:
        return encode_error(error)


def supported_operations(provider: object) -> frozenset[str]:
    """Which of this binding's operations ``provider`` actually implements.

    For a service declaring its own surface honestly. A provider serving only the core
    returns two entries, not four — "declare only what you implement" is the rule on the
    harness side and there is no reason a service gets to be looser about it.
    """
    return frozenset(
        operation
        for operation in RemoteMemoryProvider.SUPPORTED_OPERATIONS
        if callable(getattr(provider, operation, None))
    )
